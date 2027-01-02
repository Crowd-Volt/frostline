#!/usr/bin/env python3
import sys
"""Launch the genuine receipt-bound simulator product on ARM Linux.

A process launch is diagnostic, never a UI or app-qualification pass by itself.
The native app is a supplied Mac-built input; no Linux app-build claim is made.
"""
import argparse
import contextlib
import ctypes
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import errno
import fcntl
from functools import cache
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import platform
import plistlib
import uuid
import re
import resource
import struct
import secrets
import select
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time


def expand_child_env_file(argv):
    """lane net-replay r2 (REVIEW-1285 pre-existing 2): launch.py hands the caller's FROSTLINE_CHILD_ENV_<NAME> values in a
    0600 file (--child-env-file PATH) instead of argv, where every user on the box reads them in /proc/PID/cmdline. Expanded
    here, in place, into the --child-env=K=V form every reader of sys.argv already knows. The file stays (in the run's 0700
    controller folder) until the launch has ended (frostline_tree.py cleanup): a runner the Go worker execs back re-reads the same command line (sys.orig_argv).
    Refused (SystemExit): a file that is not ours, not a regular file, group/other readable, or malformed."""
    out, i = [], 0
    while i < len(argv):
        a = argv[i]
        if a == '--child-env-file' or a.startswith('--child-env-file='):
            path = a.split('=', 1)[1] if '=' in a else (argv[i + 1] if i + 1 < len(argv) else '')
            i += 1 if '=' in a else 2
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
            except OSError as e:
                raise SystemExit('run.py: --child-env-file %s: %s' % (path, e.strerror))
            with os.fdopen(fd, 'rb') as f:
                st = os.fstat(f.fileno())
                if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077 or st.st_size > 1 << 20:
                    raise SystemExit('run.py: --child-env-file must be our own regular file, mode 0600, at most 1 MiB')
                doc = json.loads(f.read().decode('utf-8'))
            if not isinstance(doc, dict) or not all(isinstance(k, str) and isinstance(v, str) and k.startswith('FROSTLINE_CHILD_ENV_')
                                                    and len(k) > 20 and '\0' not in v for k, v in doc.items()):
                raise SystemExit('run.py: --child-env-file holds FROSTLINE_CHILD_ENV_<NAME>: string pairs only')
            out += ['--child-env=%s=%s' % kv for kv in sorted(doc.items())]
            continue
        out.append(a)
        i += 1
    return out


# The stack entry point selects paths and policy before the runner loads any infrastructure.
@dataclass(frozen=True)
class LaunchConfig:
    infrastructure: Path
    source_root: Path
    lab_inputs: Path
    entrypoint: Path
    app_nofile: int | None = None
    census_source: Path | None = None
    xctest: bool = False


PROVIDER_ENTRYPOINT = Path(__file__).resolve()
# The lab tree's inputs (an installed kit reads home/infra/ios-linux-lab). os.path's expanduser leaves the `~` for an account without a home;
# Path's raises, and a device tree has no HOME and may not reach the service that knows the account (a socket in /run: homed, LDAP, AD).
LAB_INPUTS = Path(os.path.expanduser('~/work/ios-linux-lab'))
DEFAULT_CONFIG = LaunchConfig(PROVIDER_ENTRYPOINT.parent.parent, PROVIDER_ENTRYPOINT.parent.parent,
                              LAB_INPUTS, PROVIDER_ENTRYPOINT)
APP_RECEIPT = '20890445808f029310d559c0592806deaf43236e344be2036db70fd5ca508716'


INDIUM_CACHE = '.frostline-indium'   # in the device's own folder (launch.py --device-data); launch.py makes it


def indium_cache_grant(device_data, child_env, path=None, name=INDIUM_CACHE):
    """SEC-H2: the one folder of the device's own data a guest may write, the Indium shader cache launch.py names and makes
    (FROSTLINE_INDIUM_CACHE = DEVICE_DATA/.frostline-indium), granted only while it is a real directory of this user that others
    cannot write; never made here. R/tmp is no guest write root: the core and the tools stage there (an `app add`, recordings,
    exec scratch), and every device of the account would reach them. SEC-3490 F1: `path`/`name` check the Metal daemons' own one."""
    path = path or dict(kv.split('=', 1) for kv in child_env or [] if '=' in kv).get('FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_CACHE')
    if not path or device_data is None or Path(path) != Path(device_data) / name:
        return []
    try:
        st = os.lstat(path)
    except OSError:
        return []
    return [path] if stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o022 else []


def msl_request_folder(cache, out_root, uid=None):
    """lab 3 v46 L3-0268: the flmslc request folder the device may write (source_guard --allow-output). The cache is host space
    at STATE/flmsl/<receipt> (flmsl_service.ensure_cache), outside every guest write root. STATE/flmsl, the cache and req/ must
    each be a real directory (lstat: never a link) owned by this user and not writable by others; otherwise a link planted by
    any earlier process of this user could turn the grant into write access elsewhere (review r2 B1)."""
    cache, uid = Path(cache), os.getuid() if uid is None else uid
    if cache.parent != Path(out_root) / 'flmsl' or not re.fullmatch(r'[0-9a-f]{12}', cache.name):
        raise SystemExit('--msl-cache must be $FROSTLINE_STATE/flmsl/<receipt>: %s' % cache)
    for p in (cache.parent, cache, cache / 'req'):
        try:
            st = os.lstat(p)
        except OSError as e:
            raise SystemExit('--msl-cache: %s: %s' % (p, e.strerror))
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != uid or st.st_mode & 0o022:
            raise SystemExit('--msl-cache: %s is not a real directory of uid %d that only it may write' % (p, uid))
    return cache / 'req'


def stack_config(home, entrypoint, *, installed, xctest):
    # Both stack modes retain the verdict10 readers and the separate provider source tree.
    lab_home = Path('/run/ios-linux-lab-1000/frostline-canon3') if installed else home
    infrastructure = (home / 'infra/runtime-verdict10' if installed
                      else lab_home.parent / 'tool/fastloop-app5-taskBfix/runtime-verdict10')
    lab_inputs = home / 'infra/ios-linux-lab' if installed else LAB_INPUTS
    census_source = lab_home / 'stack/tools/census.m'
    return LaunchConfig(infrastructure, home / 'frostline/runtime', lab_inputs, entrypoint,
                        app_nofile=4096, census_source=census_source, xctest=xctest)


def launch_limits(cpus, app_nofile):
    taskset = ['taskset', '-c', cpus, 'prlimit']
    nice = ['--', 'nice', '-n', '10']
    helpers = taskset + ['--as=12884901888'] + nice
    # App and its source guard get 32 GiB of address space for simulator reservations.
    app = taskset + ['--as=34359738368']
    if app_nofile is not None:
        app += [f'--nofile={app_nofile}']
    return helpers, app + nice


def app_limits_for(app_limits, launch_secrets):
    """metal-16 SEC L3: a launch with any --secret-arg or --secret-env value runs the app chain with RLIMIT_CORE 0 (prlimit
    --core=0: soft and hard, so nothing below raises it): no Linux core file of a process that held the values."""
    if not (launch_secrets.get('env') or secret_arg_order(launch_secrets)):
        return app_limits
    i = app_limits.index('--')
    return app_limits[:i] + ['--core=0'] + app_limits[i:]


# canon4.35.3: darlingserver's soft RLIMIT_NOFILE (DARLINGSERVER_NOFILE; see darlingserver_nofile).
DARLINGSERVER_NOFILE_DEFAULT = 65536


# lab 4 L4-0047: with --verdict-cache every sha() below goes through a persistent content-verdict store
# (ui-runtime-inputs/verdicts.py): a full hash is reused only while the file's kernel identity (dev, inode, size,
# mtime_ns, ctime_ns) is unchanged. Without the option, or when the store is not protected, every call reads the file.
_VERDICTS = None


# lab 2 C14: frameworks DisplayHost itself dlopen()s by their composed-runtime path (framework_pins below). The resource view
# keeps their executables as symlinks to that path, so one process never maps a second identity of the same image.
PROVIDER_PINNED_FRAMEWORKS = frozenset({'BoardServices', 'UIKitServices', 'BaseBoard', 'FrontBoardServices', 'QuartzCore', 'UIKitCore',
                                        'BackBoardServices'})

LSD_SCAN_EPOCH = 'c11-c12-c30'   # lab 2 C19: the Darling behaviour lsd's system scan depends on (statfs fsid + getattrlist volumes; C30: file ids, PATH_FROM_ID)


def lsd_scan_epoch(stamp):
    """what a kept LaunchServices database of that iOS was made with (STAMP: its version). Until the view held the programs of iOS 27's own apps
    and extensions as files (resource_view.py ls_bundle_file), its databases named none of them; those of iOS 26 were right and stay"""
    return LSD_SCAN_EPOCH + ('-programs' if int((stamp.get('runtime_version') or '0').split('.')[0]) >= 27 else '')


# lab 2 C188: device settings (frostline up --reduce-motion etc.): name -> (preference domain, key). Accessibility keys are
# what libAccessibility's _AXS getters read; the keyboard keys are TextInput's (TIPreferencesController, domain
# com.apple.keyboard.preferences).
DEVICE_SETTINGS = {
    'reducemotion': ('com.apple.Accessibility', 'ReduceMotionEnabled'),
    'nonblinkingcursor': ('com.apple.Accessibility', 'PrefersNonBlinkingCursorIndicator'),
    'autocorrect': ('com.apple.keyboard.preferences', 'KeyboardAutocorrection'),
    'prediction': ('com.apple.keyboard.preferences', 'KeyboardPrediction'),
}


def accessibility_seed(args, environ):
    """The accessibility + automation switch written at launch (FROSTLINE_UITEST_AX_SEED=0: none). On for a UI test run (lab 2 C105, MEASURED t47) and axrt (it wins over noaxlazy as in the env chain); OFF by default, since a saved switch loads the AccessibilityBundles inside the launch (+1.5 s first_ui, ax-launch-cost) and the observer starts the runtime after the first frame (text_input.m ax_runtime_after_first_frame)."""
    return {} if environ.get('FROSTLINE_UITEST_AX_SEED', '1') == '0' or not (args.ax_systemwide_server or args.accessibility_runtime) and args.no_lazy_accessibility_runtime else dict.fromkeys(('ApplicationAccessibilityEnabled', 'AutomationEnabled'), bool(args.ax_systemwide_server or args.accessibility_runtime))


SEED_PLIST_MAX = 16 << 20   # a preference file the seed starts from (a domain is kilobytes; bigger ones are named, not read)


def seed_plist_read(anchor, path, refused):
    """PATH's bytes through guest_read, at most SEED_PLIST_MAX; one larger is named in REFUSED (OSError either way)"""
    try:
        return guest_read(anchor, path, SEED_PLIST_MAX)
    except OSError as error:
        if error.errno == errno.EFBIG and refused is not None:
            refused.append({'path': str(path), 'why': 'larger than %d bytes' % SEED_PLIST_MAX})
        raise


def seed_device_preferences(prefix, domain, seed, app_data_store=None, user_only=(), refused=None):
    """Merge SEED into DOMAIN's device-user and managed preference files under PREFIX; returns (paths, user values now).
    The app data restore keeps a seeded file's bytes over the saved one, so the device user's file starts from the saved
    copy in APP_DATA_STORE: a value set at an earlier launch is kept (lab 2 C188). USER_ONLY keys leave the managed file.
    A file too large to read is named in REFUSED."""
    paths = [Path(prefix) / ('Users/runner/Library/Preferences/%s.plist' % domain),
             Path(prefix) / ('Library/Managed Preferences/mobile/%s.plist' % domain)]
    user_now, anchor = {}, guest_root(prefix)
    for path in paths if seed else paths[:1]:   # no seed: only carry the user's saved values (no managed file)
        srcs = [path]
        if path == paths[0] and app_data_store:
            srcs = [Path(app_data_store) / h / ('Library/Preferences/%s.plist' % domain) for h in ('home', 'home.old')] + srcs
        current, used = {}, None
        for src in srcs:   # each through guest_read: the device's file below its write root, a saved copy below the store
            try:
                raw = seed_plist_read(anchor if src == path else Path(app_data_store), src, refused)
            except OSError:
                continue
            try:
                current, used = plistlib.loads(raw), src
                break
            except Exception:
                current = {}
        there = guest_lstat(anchor, path) is not None
        if not there and not seed:   # nothing saved, nothing asked: leave the domain alone
            if used is None:
                continue
        want, drop = (seed, []) if path == paths[0] else ({k: v for k, v in seed.items() if k not in user_only}, [k for k in user_only if k in current])
        if (want or there or used is not None) and (any(current.get(k) is not v for k, v in want.items()) or drop or not there or (used is not None and used != path)):
            current = dict({k: v for k, v in current.items() if k not in drop}, **want)
            guest_write(anchor, path, plistlib.dumps(current, fmt=plistlib.FMT_BINARY), parents=True)
        if path == paths[0]:
            user_now = current
    return paths, user_now


DICTATION_PLIST = 'Library/Preferences/com.apple.assistant.support.plist'
DICTATION_SEED = {'Offline Dictation Status': {}}


def seed_home_folders(anchor, prefix, bundle_id, ssrd_home, automation):
    """the new home's first folders and links, by folder fd below ANCHOR (the guest write root): a name already there stops it"""
    home = Path(prefix) / 'Users/runner'
    if ssrd_home:
        guest_mkdir(anchor, Path(prefix) / 'shared-resources/var')
        guest_symlink(anchor, '../../shared-resources/var', home / 'var')
    if automation:   # in the var link's target (outside the home), opened from the prefix, not through the link
        guest_mkdir(anchor, (Path(prefix) / 'shared-resources/var' if ssrd_home else home / 'var') / 'db/com.apple.dt.automationmode',
                    parents=True, exist_ok=True)
    # CoreSimulator makes the app's cache and support containers before launch; this prefix has no such service, so seed them
    for relative in ['Library/Preferences', 'Library/Caches', 'Library/Application Support', 'Library/Caches/' + bundle_id,
                     'Library/Application Support/' + bundle_id + '/RCTAsyncLocalStorage_V1', 'Documents', 'tmp', 'Media',
                     'Library/Shortcuts']:   # the service of Shortcuts opens its database there and does not make the folder
        guest_mkdir(anchor, home / relative, parents=True)
    # Photos keeps its library at the literal /var/mobile/Media, not $HOME (MEASURED 4.38.37): linked into the saved home, it persists
    guest_symlink(anchor, '../../Users/runner/Media', Path(prefix) / 'var/mobile/Media', parents=True)


def forget_voice_load(anchor, home):
    """Lets the next start fill the list of voices. axassetsd starts with an empty voice database and runs each loader once per boot:
    com.apple.SpeakSelection's PreferencesLastLoadedOn says at which kern.boottime it ran. Here that is the machine's, the same for
    every phone it starts, and the preference is in the saved HOME, so from the second start on there was not one voice. A phone's start
    is its boot: the key goes, the user's own choices in the file stay. True = it was there. ANCHOR is the guest write root."""
    path = Path(home) / 'Library/Preferences/com.apple.SpeakSelection.plist'
    try:
        prefs = plistlib.loads(guest_read(anchor, path, SEED_PLIST_MAX))
        if prefs.pop('PreferencesLastLoadedOn', None) is None:
            return False
        guest_write(anchor, path, plistlib.dumps(prefs, fmt=plistlib.FMT_BINARY))
    except Exception:   # noqa: BLE001 - no such file, or one that is no dictionary of preferences: nothing to forget
        return False
    return True


# What iOS's own code opens in a simulator at /System/Library/..., not below its runtime root: on a Mac the Mac's own copy answers,
# here nothing did. These paths are from x86sim's list (tools/launcher/core/src/boot/prep.rs, host_bundles, at 02a0b917, first in
# its commits 416b26ee and 3faae5a6; GPL-3.0-or-later, Copyright (C) 2025-2026 the x86Sim authors; see NOTICE):
MAC_SIDE_BUNDLES = (
    # the SF Symbols catalogs. Without them CoreLocationUI's button measures 1 by 1 and ends the app when it is shown
    'CoreServices/CoreGlyphs.bundle', 'CoreServices/CoreGlyphsPriority.bundle', 'CoreServices/CoreGlyphsPrivate.bundle',
    # the built-in voices. Without them AVSpeechSynthesisVoice.speechVoices() is empty and nothing is ever said
    'PrivateFrameworks/TextToSpeechMauiSupport.framework')
# From iOS 27 on also the logo of "Sign in with Apple" (+[AKUIBundleProvider bundle], read in 27.2: bundleWithPath: this very path). Without it
# iOS 27.2 ends the app that shows the button: "Assertion failed: (page)", AKAuthorizationAppleIDButtonDrawing.m. iOS 26.5 names the path
# too and draws the button without an answer there, so it keeps the button that it has
MAC_SIDE_BUNDLES_27 = (   # own_row: an iOS with a library cache of its own
    *MAC_SIDE_BUNDLES, 'PrivateFrameworks/AuthKitUI.framework')


def link_mac_side_bundles(prefix, names=MAC_SIDE_BUNDLES):
    """Links in PREFIX to the runtime's own copies in its resource view, through the host path as --host-system-cf's link: the view's
    links climb out of the prefix, so a path from the prefix's root would not resolve. A runtime without one gets no link. Returns
    the names that were linked."""
    linked, view = [], Path(prefix).resolve() / 'runtime-resources'
    for name in names:
        link = Path(prefix) / 'System/Library' / name
        try:
            there = _view_host_path(view, 'System/Library/' + name).is_dir()
        except AssertionError:   # its word for "the view has no such name"
            there = False
        if there and not os.path.lexists(link):
            link.parent.mkdir(parents=True, exist_ok=True)
            os.symlink('/Volumes/SystemRoot%s/System/Library/%s' % (view, name), link)
            linked.append(name)
    return linked


# Frameworks that Apple made public, and that its own libraries still open by the private name. The runtime has a link there, but the
# loader of an iOS with a library cache of its own finds a library by the name in that cache: no name, no library, whatever the
# runtime's folder says. Its last try is the real path of the name as it stands, which on a Mac is the Mac's own link to the public
# folder. Without one Foundation ends the app that loads a picked photo ("Assertion failed: (frameworkLibrary)", NSItemProvider.m).
# These are all such names in 27.2's cache (24B8117); the private links into the cryptex are in it under their own names.
MOVED_FRAMEWORKS = ('FileProvider', 'FinanceKitUI', 'LinkPresentation', 'QuickLookThumbnailing')


def link_moved_frameworks(prefix, runtime_root, names=MOVED_FRAMEWORKS):
    """/System/Library/PrivateFrameworks/X.framework in PREFIX as a link to /System/Library/Frameworks/X.framework, a folder there with
    the runtime's own Info.plist. A name the runtime does not link so, or that PREFIX already has, stays as it is. Returns the names."""
    linked, public = [], Path(prefix) / 'System/Library/Frameworks'
    for name in names:
        bundle = name + '.framework'
        old, link = Path(runtime_root) / 'System/Library/PrivateFrameworks' / bundle, Path(prefix) / 'System/Library/PrivateFrameworks' / bundle
        if not old.is_symlink() or os.readlink(old) != '../Frameworks/' + bundle or any(os.path.lexists(p) for p in (link, public / bundle)):
            continue
        (public / bundle).mkdir(parents=True)
        os.symlink('/Volumes/SystemRoot%s/System/Library/Frameworks/%s/Info.plist' % (runtime_root, bundle), public / bundle / 'Info.plist')
        link.parent.mkdir(exist_ok=True)
        os.symlink('../Frameworks/' + bundle, link)
        linked.append(name)
    return linked


def framework_service_tag(program):
    """The job tag of a framework's XPC service: its program's name. One with a reverse-DNS name (MapKit's) gets a tag of the shape every
    --launchd-job has, so that --daemon-indium-metal (launch.py METAL_DAEMONS) and spawn_env.h can name it."""
    return program if re.fullmatch(r'[A-Za-z0-9_-]+', program) else re.sub(r'[^a-z0-9_]', '_', program.lower())


def seed_keychain_folder(anchor, home):
    """securityd's keychain folder in HOME (a device's data/Library/Keychains), by folder fd below ANCHOR"""
    guest_mkdir(anchor, Path(home) / 'Library/Keychains', parents=True, exist_ok=True)


def seed_trust_store(anchor, home, roots_dir, module):
    """lab 4 L4-0123: the device user trust store (simctl keychain add-root-cert) from the roots in ROOTS_DIR, built by the tools'
    trust_roots.py (MODULE) in a folder of its own and written into HOME by folder fd below ANCHOR. Returns its record or None."""
    spec = importlib.util.spec_from_file_location('frostline_trust_roots', module)
    trust_roots = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(trust_roots)
    if (built := trust_roots.seed_store(roots_dir)) is None:   # no root left (untrust --all): the store a kept home brought back goes
        return guest_unlink(anchor, Path(home) / trust_roots.STORE_REL)
    guest_write(anchor, Path(home) / trust_roots.STORE_REL, built[0], mode=0o600, parents=True)
    return built[1]


def copy_users_seed(run, users_seed):
    """canon4.8 P77: the seeded home's folders and files (USERS_SEED; links are left out) into RUN/users-seed, by folder fd below RUN"""
    for rel, data in users_seed:
        if isinstance(data, str):   # lab 2 C116: a link
            continue
        if data is None:
            guest_mkdir(run, Path(run) / 'users-seed' / rel, parents=True, exist_ok=True)
        else:
            guest_write(run, Path(run) / 'users-seed' / rel, data, parents=True)


def seed_plist_start(anchor, path, store, refused=None):
    """(the preferences PATH starts from, the saved copy used): the saved copy in the app-data STORE (home, then home.old; the
    app data restore keeps a seeded file's bytes over the saved one), else PATH; each read through guest_read (the store's copy
    below the store: the save keeps the app's links as links, none is followed); {} when neither is there or parses"""
    saved = raw = None
    for c in (Path(store) / h / 'Library/Preferences' / path.name for h in (('home', 'home.old') if store else ())):
        with contextlib.suppress(OSError):
            saved, raw = c, seed_plist_read(Path(store), c, refused)
            break
    for c in (saved, path):
        try:
            if c is not None:
                return plistlib.loads(raw if c is saved else seed_plist_read(anchor, c, refused)), saved
        except Exception:   # noqa: BLE001 - missing, refused or not a plist: the next one
            pass
    return {}, saved


def seed_home_preferences(anchor, home, args, record):
    """the device user's first preferences in HOME, each written by folder fd below ANCHOR (guest_write: a new file renamed over
    the name, no link followed) and read back through guest_read. Returns the dictation seed's sha256."""
    prefs = home / 'Library/Preferences'
    # assistantd normally writes com.apple.assistant.support
    # "Offline Dictation Status" (a dictionary). It does not run here, so
    # the key is absent; AFDictationConnection then never caches its
    # offline-language set and re-posts availability-changed on every
    # query (lab 3 flow30: 83,543 _tellSpeechDelegateAvailabilityChanged).
    # Seed the value assistantd would write with no offline assets.
    dictation = guest_write(anchor, home / DICTATION_PLIST, plistlib.dumps(DICTATION_SEED, fmt=plistlib.FMT_BINARY), parents=True)
    store, refused = getattr(args, 'app_data_store', None), []
    # lab 4 t92 (board v2 cause 4): a new Mac simulator device has AppleLanguages (en-US) and AppleLocale en_US in its global
    # domain. Ours had neither, so every process without launch arguments (the app XCUIApplication launches, extensions,
    # daemons) resolved Locale.current = en_001 and preferredLanguages = en-001 (currency "US$"; MEASURED board v2 env steps).
    # Written to the device user's global domain only when it has no AppleLanguages (app data persists, so a language set in
    # Settings or with `defaults write -g` stays), or always with --device-locale-force (frostline up --language/--locale).
    # Not a managed preference: those outrank the argument domain and would beat the app's own -AppleLanguages arguments.
    gp = prefs / '.GlobalPreferences.plist'
    if args.device_language is not None:
        now, saved = seed_plist_start(anchor, gp, store, refused)
        want = {'AppleLanguages': [args.device_language], 'AppleLocale': args.device_locale}
        if args.device_locale_force or not now.get('AppleLanguages'):
            now.update(want)
        guest_write(anchor, gp, plistlib.dumps(now, fmt=plistlib.FMT_BINARY), parents=True)
        record['device_locale_seed'] = {'path': str(gp), 'wanted': want, 'forced': bool(args.device_locale_force),
                                        'from_saved': saved is not None, 'value': {k: now.get(k) for k in want}}
    # lab 2 C50: the keyboard's one-time "slide to type" introduction counts as already shown, as on the reference
    # simulator (the glass ground truth's keyboard; FROSTLINE_KEYBOARD_INTRO=1 shows it). With the hosted kbd (TextInput
    # preferences now answer) the keyboard otherwise replaces its keys with that card on the first focus (MEASURED t13 k13c).
    kb = prefs / 'com.apple.keyboard.preferences.plist'
    if os.environ.get('FROSTLINE_KEYBOARD_INTRO', '0') != '1' and guest_lstat(anchor, kb) is None:
        value = {'DidShowContinuousPathIntroduction': True}
        record['keyboard_intro_seed'] = {'path': str(kb), 'sha256': guest_write(anchor, kb, plistlib.dumps(value, fmt=plistlib.FMT_BINARY)),
                                         'value': value}
    # lab 2 t122: the device's keyboard set. The pinned Apple test device (en-US) has one keyboard, English QWERTY, and so no
    # Emoji key; ours had no AppleKeyboards at all, so TextInput built its default set (English + Emoji) and every keyboard
    # showed an Emoji key and "123" for ".?123" (MEASURED lab 4 t93 board v2, Ice Cubes 02-wait). Written to the device user's
    # global domain only when it names no keyboards (app data persists, so a set changed in Settings stays), starting from
    # the saved copy as the locale seed does, for an English locale only (another locale's default layout is not known
    # here). FROSTLINE_DEVICE_KEYBOARDS=0 = off.
    if fl_switch('FROSTLINE_DEVICE_KEYBOARDS') != '0':
        now, saved = seed_plist_start(anchor, gp, store, refused)
        loc = str(now.get('AppleLocale') or getattr(args, 'device_locale', None) or 'en_US')
        if not now.get('AppleKeyboards') and loc.startswith('en'):
            now['AppleKeyboards'] = ['%s@sw=QWERTY;hw=Automatic' % loc.split('@')[0]]
            now['AppleKeyboardsExpanded'] = 1
            guest_write(anchor, gp, plistlib.dumps(now, fmt=plistlib.FMT_BINARY), parents=True)
            record['device_keyboards_seed'] = {'path': str(gp), 'value': now['AppleKeyboards'], 'from_saved': saved is not None}
    if refused:
        record.setdefault('saved_preferences_refused', []).extend(refused)
    return dictation


def _view_host_path(view, guest):
    """lab 2 L2-SS-0011: the host path of a guest path inside the resource view, following the view's links on the host; a
    Darling host-escape link (/Volumes/SystemRoot/<host path>) is translated, every other absolute target stays in the view."""
    p = Path(view)
    for part in Path(guest.lstrip('/')).parts:
        p = p / part
        for _ in range(40):
            if not p.is_symlink():
                break
            t = os.readlink(p)
            through = Path(os.path.normpath(p.parent / t)).parent
            if through.parent == Path(view) / '.d':   # an escape through a folder link of the view (resource_view.FOLDERS)
                t = os.readlink(through) + '/' + os.path.basename(t)
            if t.startswith('/Volumes/SystemRoot/'):
                p = Path(t[len('/Volumes/SystemRoot'):])
            elif t.startswith('/'):
                p = Path(view) / t.lstrip('/')
            else:
                p = Path(os.path.normpath(p.parent / t))
    assert p.exists(), guest
    return p


def system_sheet_job(view, label):
    """--system-sheet: the job of one of iOS's own sheets, from the runtime's LaunchAngels plist (on an iPhone RunningBoard keeps these
    and starts one when somebody asks for its sheet): {spec, program, services, tag, label}, or None when this runtime has none of LABEL.
    /Applications/<name>.app instead of a label: a sheet that is an app of iOS's without such a plist (the contacts' second page). It has no service
    anybody asks for, so its bundle id stands for one, and it is started by the question alone (launcher.c linux_display_job_open_view_service).
    The tag has the view services' vs_ in front: a sheet is an app of iOS that draws into a place given to it, as they are."""
    app = re.fullmatch(r'/Applications/[A-Za-z0-9_-]+\.app', label)
    if not app and not re.fullmatch(r'[A-Za-z0-9._-]+', label):
        raise RuntimeError('--system-sheet %r: not a job label' % label)
    def there(guest):
        try:
            return _view_host_path(view, guest)
        except AssertionError:   # this runtime has no such file
            return None
    plist = there(label + '/Info.plist' if app else '/System/Library/LaunchAngels/%s.plist' % label)
    if not plist:
        return None
    import plistlib
    job = plistlib.loads(plist.read_bytes())
    if app:
        bundle, executable = str(job.get('CFBundleIdentifier') or ''), str(job.get('CFBundleExecutable') or '')
        job = {'Label': label, 'Program': '%s/%s' % (label, executable) if re.fullmatch(r'[A-Za-z0-9_-]+', executable) else '', 'MachServices': {bundle: True}}
    program = job.get('Program') or (job.get('ProgramArguments') or [''])[0]
    names = sorted(job.get('MachServices') or {})
    if job.get('Label') != label or not program.startswith('/') or not names or not all(re.fullmatch(r'[A-Za-z0-9._-]+', n) for n in names):
        raise RuntimeError('--system-sheet %s: its job names no program or no service' % label)
    host = there(program)
    if not host or not host.is_file() or set(str(host)) & set(':|'):
        return None
    return {'spec': program if host == Path(view) / program.lstrip('/') else '/' + str(host), 'program': program, 'services': names,
            'label': 'UIKitApplication:' + names[0] if app else label, 'tag': 'vs_' + re.sub(r'[^a-z0-9_]', '', os.path.basename(program).lower())[:40]}


def system_sheet_asker(sheets, jobs):
    """The tag of the daemon that may ask for a sheet of iOS's own that does not ask for itself (LINUX_DISPLAY_SHEET_ASKERS): tccd, for the contacts'
    second page, on a phone that has both. '' = nobody, and no daemon finds SpringBoard's service for it."""
    return (jobs.get('com.apple.tccd') or {}).get('tag') or '' if any(label.startswith('/Applications/') for label in sheets) else ''


def observer_addition_base(src):
    """(folder, installed): where the shipped extensions' observer sources live. Installed: FROSTLINE_HOME/libexec/frostline;
    source tree: canon/extensions beside runtime/."""
    home = os.environ.get('FROSTLINE_HOME')
    return (Path(home) / 'libexec/frostline', True) if home else (Path(src).resolve().parent / 'canon/extensions', False)


def prebuilt_roots(run, src):
    """canon4.10 P99 + B10: the folders a prebuilt key names by placeholder, longest first. <EXT> (#1334's extension observer
    sources) is the source tree's canon/extensions where the kit is recorded and libexec/frostline where it is installed, so a
    recorded observer-addition-compile matches on an installed box, and its source is hashed into the key like <SRC>'s."""
    roots = [(str(run), '<RUN>'), (str(src), '<SRC>'), (str(observer_addition_base(src)[0]), '<EXT>')]
    return sorted(roots, key=lambda r: -len(r[0]))


def prebuilt_norm_arg(a, roots):
    for root, mark in roots:
        a = a.replace(root, mark)
    return a


def prebuilt_unnorm_arg(a, roots):
    for root, mark in roots:
        a = a.replace(mark, root)
    return a


# Pieces of linux-ui-observer that every process with an app's own code needs, with their compiler flags. A normal start has them in
# LinuxUIObserver.dylib. The app under a UI test, Apple's view services and an app's extensions load no observer: there they are in
# FrostlineHostedTree.dylib and FrostlineXPCServiceRole.dylib. An extension loads both, so each piece works once (first_copy.h).
# canon/stack/runner/tests/test_app_code_pieces.py lists what the observer has besides, and why the others do without it.
APP_CODE_PIECES = {'log_objects.m': ['-fobjc-arc', '-fblocks', '-O2'], 'swift_deadline.m': ['-fblocks', '-O0']}
# Pieces for what a process shows or what a look reads of it: in FrostlineHostedTree.dylib only, which every process with a screen loads, an extension too.
APP_SCREEN_PIECES = {'symbol_names.m': ['-fobjc-arc', '-fblocks', '-O2'], 'gradient_space.m': ['-fobjc-arc', '-fblocks', '-O2'],
                     'rb_shadow_guard.m': ['-fobjc-arc', '-fblocks', '-O2'],
                     # on a phone without Metal: Core Image on the CPU, large OpenGL textures, OpenGL at the edge of the screen
                     'ci_context.m': ['-fobjc-arc', '-fblocks', '-O2'], 'gl_clip_edge.m': ['-fobjc-arc', '-fblocks', '-O2'],
                     'gl_texture_limit.m': ['-fobjc-arc', '-fblocks', '-O2', '-Wno-deprecated-declarations'],
                     'two_screens_keyboard.m': ['-fobjc-arc', '-fblocks', '-O2'],   # the keyboard of a phone that folds; asleep on every other
                     'motion_sim.m': ['-fobjc-arc', '-fblocks', '-O2', '-Wno-unused-parameter', '-DFROSTLINE_HOSTED_TREE=1']}   # there on in the app under a UI test only


def observer_addition_sources(src):
    """#1334: Objective-C sources the kit's shipped extensions add to LinuxUIObserver.dylib (libexec/frostline/<name>/observer/*.m;
    source tree: canon/extensions/<name>/observer/*.m). Installed: only regular files owned by root and not writable by group or
    others (the kit's own files); nothing a caller can place. Each one carries its own constructor; the receipt names each by
    its sha256."""
    base, installed = observer_addition_base(src)
    out = []
    for p in sorted(base.glob('*/observer/*.m')):
        try:
            st = os.lstat(p)
        except OSError:
            continue
        if stat.S_ISREG(st.st_mode) and not (installed and ((st.st_uid != 0 and not store_trust().shared(p)) or st.st_mode & 0o022)):
            out.append(p)
    return out


def sha(path):
    if _VERDICTS is not None:
        return _VERDICTS.sha(path)
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for b in iter(lambda: f.read(1024 * 1024), b''):
            h.update(b)
    return h.hexdigest()


CHECKED_FILE_YOUNG_NS = 2 * 10**9   # file_digest.h FL_FILE_YOUNG_NS


def checked_file(path, digest, digest_of):
    """PATH's row for DisplayHost (file_digest.h fl_files_checked) when it has this DIGEST, else None: with it DisplayHost takes the file
    with this inode, size and these times for read through. A file that changed meanwhile gets no identity that it still has, and one that
    changed moments before (CHECKED_FILE_YOUNG_NS, as there) no row but '': another change in the same tick of the kernel's clock would
    look like none, so DisplayHost reads it."""
    s, asked = os.stat(path), time.time_ns()   # how old it was before it was read, which takes a while
    if digest_of(path) != digest:
        return None
    if asked - s.st_ctime_ns < CHECKED_FILE_YOUNG_NS:
        return ''
    return '%s %d %d %d.%09d %d.%09d;' % (digest, s.st_ino, s.st_size, *divmod(s.st_mtime_ns, 10**9), *divmod(s.st_ctime_ns, 10**9))


def _tail_lines(anchor, path, lines=40, cap=16384):
    """lab 3 v144: the last `lines` lines of the guest file PATH below the write root ANCHOR (at most `cap` bytes from its end, read
    through guest_read), None when unreadable or refused. The server-death watch uses this copy: kits run the frozen arm-hello copy
    (tool/015d75f57f53), which has no _tail_lines, and their provider tree ships no runtime/arm-hello, so in 4.37.7 the watch raised
    AttributeError and no death was recorded."""
    try:
        return guest_read(anchor, path, cap, tail=True).decode('utf-8', 'replace').splitlines()[-lines:]
    except OSError:
        return None


# D367 (#3039): darlingserver's own fatal-signal line (D187/D202; tid=, thread= since D367), as its handler writes it to server.log,
# for the signals that handler takes
SERVER_FATAL = re.compile(r'^darlingserver: d187-fatal-signal (sig=(\d{1,3}) code=-?\d{1,10} addr=0x[0-9a-f]{1,16} sender_pid=\d{1,10})'
                          r'(?: (tid=\d{1,10} thread=(?:main|worker)))?$')
SERVER_FATAL_SIGS = {1, 2, 3, 4, 5, 6, 7, 8, 11}


def server_fatal_text(pid, sig, log):
    """D367: the runner's frostline-server-fatal line for a death by SIG: the last fatal-signal line naming SIG (F6), read through
    LOG, the runner's own server.log file (the inode the server writes to, whatever name the guest left there: SEC-3056 F1), else
    line=none; nothing for a signal the handler does not take"""
    if sig not in SERVER_FATAL_SIGS:
        return ''
    try:
        with open('/proc/self/fd/%d' % log.fileno(), 'rb') as f:
            f.seek(max(0, os.fstat(f.fileno()).st_size - 16384))
            tail = f.read(16384).decode('utf-8', 'replace').splitlines()
    except (OSError, ValueError, AttributeError):
        tail = []
    m = next((m for m in (SERVER_FATAL.match(x.rstrip('\r')) for x in reversed(tail)) if m and int(m[2]) == sig), None)
    if not m:
        return 'frostline-server-fatal pid=%d line=none\n' % pid
    return 'frostline-server-fatal pid=%d %s %s\n' % (pid, m[1], m[3] or 'tid=0 thread=unknown')


_LOADED = {}   # go-device-worker r2: name -> (path, sha256 at load, module); a resumed runner loads the same files again


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    try:
        _LOADED[name] = (str(path), sha(path), module)
    except OSError:
        pass
    return module


@cache
def store_trust():
    """tenancy P2: the rule for "root's file / the shared store's file" inside the launcher's namespace (see store_trust.py)"""
    return load('runtime_store_trust', Path(__file__).resolve().parent.parent / 'ui-runtime-inputs/store_trust.py')


def app_launch_receipt(app_dir, expected_digest, xct_path, record):
    receipt_path = app_dir / 'receipt.json'
    assert sha(receipt_path) == expected_digest
    xct = None
    if xct_path:
        config_bytes = xct_path.read_bytes()
        xct = json.loads(config_bytes)
        assert xct['app_receipt_sha256'] == expected_digest
        record['xct'] = dict(xct, config=str(xct_path), config_sha256=hashlib.sha256(config_bytes).hexdigest())
    receipt = json.loads(receipt_path.read_text())
    kinds = ('existing-real-demoapp-simulator-product-input', 'frostline-generic-simulator-app-input')
    if xct:
        kinds += ('frostline-xctest-host-input',)
    assert receipt['kind'] in kinds
    return receipt, xct


def copy_hosted_test_bundle(app, prefix, xct, record):
    # Only the hosted test bundle is private and writable. The host and user's products stay authenticated.
    test_source = app / 'PlugIns' / Path(xct['child_env']['XCTestBundlePath']).name
    assert test_source.is_dir() and not test_source.is_symlink()
    test_parent = prefix / 'frostline-tests'
    test_parent.mkdir()
    test_copy = test_parent / test_source.name
    subprocess.run(['cp', '-a', '--reflink=auto', str(test_source), str(test_copy)], check=True)
    for entry in [test_copy, *test_copy.rglob('*')]:
        if not entry.is_symlink():
            os.chmod(entry, entry.stat().st_mode | (0o700 if entry.is_dir() else 0o600))
    record['xct_writable_bundle'] = {'source': str(test_source), 'path': str(test_copy),
                                    'copy': 'reflink-auto', 'scope': 'hosted test bundle only'}
    return test_copy


def configure_xct_launch(xct, argv, env, app_copy, executable, software_display, test_copy, record, run=None):
    # dyld_sim needs the host escape path to find images (lab 3 l3-194).
    darwin_app = '/Volumes/SystemRoot' + str(app_copy)

    def subst(value):
        return (value.replace('@APPDIR@', darwin_app.rsplit('/', 1)[0])
                .replace('@APP@', darwin_app).replace('@SIMROOT@', env['SIMULATOR_ROOT'])
                .replace('@RUN@', '/Volumes/SystemRoot' + str(run)))   # the launch's own folder, which the test may write

    def child_env(name, value):
        key = 'FROSTLINE_CHILD_ENV_' + name
        # Keep inserts already set for the DisplayHost child, including the Indium Metal layer.
        old = env.get(key) if name == 'DYLD_INSERT_LIBRARIES' else None
        env[key] = (old + ':' if old else '') + subst(value)

    env.update({k: subst(v) for k, v in xct.get('env', {}).items()})
    for k, v in xct.get('child_env', {}).items():
        child_env(k, v)
    if xct['mode'] == 'hosted':
        env['FROSTLINE_CHILD_ENV_XCTestBundlePath'] = '/Volumes/SystemRoot' + str(test_copy)
    record['xct_paths'] = {'darwin_app': darwin_app, 'simulator_root': env['SIMULATOR_ROOT']}
    if xct['mode'] == 'logic':
        agent = Path(record['resource_view']['view_root']) / 'Developer/Library/Xcode/Agents/xctest'
        assert agent.is_file(), agent
        assert software_display, 'logic bundles run as the DisplayHost child (bootstrap registry, daemons)'
        for k, v in xct.get('env', {}).items():
            env.pop(k, None)
            child_env(k, v)
        exe = str(app_copy / executable)
        assert argv.count(exe) == 1, 'app executable not in argv'
        argv[argv.index(exe)] = str(agent)
    argv = [subst(a) if isinstance(a, str) else a for a in argv]
    record['xct_launch'] = {'argv': argv, 'env': recorded_env({k: v for k, v in env.items()
                                                               if 'XCT' in k or k.startswith(('DYLD_', 'FROSTLINE_CHILD_ENV_', 'TZ'))})}
    return argv


DNS_SD_BEFORE_S = 600   # the longest preparation that the name service is there for beside the launch's own bound (dns_sd_end stops it with the launch)
DNS_SD_MOST_S = 86420   # serve.py's own limit


def dns_sd_start(args, run, record, dns_out, dns_out_identity):
    """a launch's DNS-SD: a Linux process that needs the device's prefix and nothing else of the launch, so it starts as soon as that is there
    and boots beside the rest of the preparation (dns_sd_ready). DNS_OUT, DNS_OUT_IDENTITY: its output folder (dns_output_check)"""
    # it counts from here, the device's own bound from the end of the preparation, which takes a minute and more on a machine's first launch
    daemon_seconds = min(DNS_SD_MOST_S, args.seconds + DNS_SD_BEFORE_S + 20)
    # serve.py's preallocated mode takes the output folder as it is and wants the guard beside it (same export, same bytes)
    daemon_argv = [os.sys.executable, '-B', '-I', str(args.dns_sd_serve), '--build-record', str(args.dns_sd_build),
                   '--build-sha256', args.dns_sd_sha256,
                   '--source-guard', str(Path(args.dns_sd_serve).resolve().parent.parent / 'arm-cpu-query/source_guard.py'),
                   '--out', str(dns_out), '--preallocated-out-identity', json.dumps(dns_out_identity, sort_keys=True),
                   '--seconds', str(daemon_seconds)]
    record['dns_sd'].update(argv=daemon_argv, out=str(dns_out), seconds=daemon_seconds)
    with (run / 'dns-sd.stdout').open('xb') as out, (run / 'dns-sd.stderr').open('xb') as err:
        dns_process = subprocess.Popen(daemon_argv, stdout=out, stderr=err, start_new_session=True, stdin=subprocess.DEVNULL)
        TimePage.launch_helper(dns_process.pid)   # it becomes the non-dumpable resident dnssd-hold
    return dns_process


def dns_sd_ready(dns_process, record):
    """before the device starts: its DNS-SD listens, or the launch fails with the daemon's own word"""
    dns_out = Path(record['dns_sd']['out'])
    deadline = time.monotonic() + 12
    while not (dns_out / 'ready.json').exists():
        if dns_process.poll() is not None or time.monotonic() >= deadline:
            # canon4.24 (wave 4, lab 4 w4-f): say why. serve.py's record names its refusal (e.g. another process on
            # UDP 5353, with its address, uid and process); give it a moment to write it, then quote it.
            why = None
            for _ in range(40):
                try:
                    res = json.loads((dns_out / 'result.json').read_text())
                    why = '; '.join(str(e) for e in res.get('errors') or [])[:600] or None
                    break
                except (OSError, ValueError):
                    if dns_process.poll() is not None and _ > 10:
                        break
                    time.sleep(0.05)
            raise RuntimeError('actual private DNS-SD socket startup failed: %s' % (
                why or ('the daemon did not report why; see %s' % (dns_out / 'stderr.log'))))
        time.sleep(0.01)
    while True:   # canon4.23: an older serve.py wrote ready.json in place; a read can see it empty for a moment
        try:
            record['dns_sd']['ready'] = json.loads((dns_out / 'ready.json').read_text())
            break
        except ValueError:
            if dns_process.poll() is not None or time.monotonic() >= deadline + 2:
                raise
            time.sleep(0.05)


def dns_sd_end(serve, record):
    """a launch's DNS-SD after its generations, every launch (serve.py runs for the bound + 20 s: a run whose app ended early waited
    it out, and run.sh's stop at the bound came first): stopped, waited for, its result.json recorded"""
    if serve.poll() is None:   # D314: SIGTERM to our own child (stops mdnsd, post-checks, result.json); no /proc read (hidepid)
        serve.send_signal(signal.SIGTERM)
        record['dns_sd']['early_stop'] = {'serve_pid': serve.pid, 'sigterm': 'serve'}
    record['dns_sd']['exit'] = serve.wait(timeout=record['dns_sd']['seconds'] + 30)
    dns_result = Path(record['dns_sd']['out']) / 'result.json'
    dns_record = json.loads(dns_result.read_text())
    record['dns_sd'].update(result={'path': str(dns_result), 'sha256': sha(dns_result)},
                            lifecycle_complete=dns_record.get('lifecycle_complete'), host_dns_unchanged=dns_record.get('host_dns_unchanged'))


def compile_lab_census(command, clang, sdk, run, source, record):
    obj = run / 'census.o'
    command('lab-census-compile', [clang, '-target', 'arm64-apple-ios15.1-simulator',
            '-isysroot', sdk, '-fobjc-arc', '-fblocks', '-O0', '-g', '-Wall', '-Wextra',
            '-c', source, '-o', obj])
    record['lab_census'] = {'source_sha256': sha(source), 'interval_seconds': 60,
                            'mechanism': 'read-only task_threads() count and /proc/self/status Threads to stderr (frostline-census)'}
    return obj


# Apple's flags of iOS 27 that a phone here turns off, each with what a phone here does without that (MEASURED on 24B8117, every other flag as
# Apple's files have it). None has an "Enabled" in its file, only the phase FeatureComplete: that iOS takes them as on is seen by what they do.
# Not asked: what Apple's own simulator does with them. iOS 26.5 (23F77) has none of the four.
KEYBOARD_FLAGS = (
    ('UIKit', 'keyboard_frontboard_scenes'),   # the keyboard is a scene that InputUI draws, an app of Apple's that no phone here runs: nothing is
    ('UIKit', 'kbarbiter_in_inputui'),         # drawn where it belongs
    ('KeyboardArbiter', 'DeferringGraph'),     # keys typed as a keyboard never reach the text field
    ('TextInputUI', 'inputui_candidate_generation_flow'),   # the app asks InputUI for the words over the keys: the row stays empty
)


def keyboard_in_app(runtime_root, already=''):
    """The value of FEATUREFLAGS_DISABLED (libsystem_featureflags' own override) for a runtime that has flags of KEYBOARD_FLAGS, None for one
    that has none of them. Without them an app draws its keyboard, takes keys and asks for words as it does on iOS 26. The runtime's own lists
    say which it has; nothing of them is changed. ALREADY: a value that is set, kept in front."""
    words = []
    for domain in dict.fromkeys(d for d, _ in KEYBOARD_FLAGS):
        try:
            names = plistlib.loads((Path(runtime_root) / 'System/Library/FeatureFlags/Domain' / (domain + '.plist')).read_bytes())
        except (OSError, ValueError):
            continue
        words += [f'{d}/{name}' for d, name in KEYBOARD_FLAGS if d == domain and isinstance(names, dict) and name in names]
    return ':'.join([already] * bool(already) + words) if words else None


def compile_glass_observers(args, config, command, clang, sdk, run, prefix, record):
    observer_objects = []
    # canon4.3 glass ON (lab 2 0002/0008-0010): hint observer (backdrop scale lift, tab glyph vibrancy drop)
    # and gate probe; the P26 shim is not linked (lab 2 0005's shim drop, correct only with the gate open).
    flags = prefix / 'runtime-resources/System/Library/FeatureFlags/GlobalDisclosures.plist'
    assert flags.is_file(), 'Liquid Glass needs the FeatureFlags runtime additions (glass-parity 0003)'
    for gname in ['glass_hint.m', 'glass_probe.m']:
        gsrc = config.source_root / 'linux-ui-observer/glass' / gname
        gobj = run / (gname[:-2] + '.o')
        command('glass-observer-compile-' + gname[:-2], [clang, '-target', 'arm64-apple-ios15.1-simulator',
                '-isysroot', sdk, '-fobjc-arc', '-fblocks', '-O0', '-g', '-Wall', '-Wextra',
                '-c', gsrc, '-o', gobj])
        observer_objects.append(gobj)
        record.setdefault('glass', {}).setdefault('observer_sources', {})[gname] = sha(gsrc)
    if config.census_source is not None and args.lab_census:
        census_obj = compile_lab_census(command, clang, sdk, run, config.census_source, record)
        observer_objects.append(census_obj)
    return observer_objects


def _tree_paths(root):
    """the path of every entry below ROOT, relative to it, as rglob('*') names them: a link is an entry and is never followed"""
    out, todo = set(), ['']
    while todo:
        folder = todo.pop()
        with contextlib.suppress(PermissionError), os.scandir(os.path.join(root, folder)) as it:
            for entry in it:
                out.add(folder + entry.name)
                if entry.is_dir(follow_symlinks=False):
                    todo.append(folder + entry.name + '/')
    return out


def verify_app(app, receipt, anchor=None):
    """APP against its receipt. ANCHOR: APP is a copy below that guest write root, and each file is hashed through guest_sha."""
    entries, root = receipt['entries'], str(app)
    assert _tree_paths(root) == {e['path'] for e in entries}, 'app inventory differs'
    top, folders = os.path.realpath(root), {''}   # FOLDERS: seen here to be real folders of the app
    for e in entries:
        path, kind = e['path'], e['kind']
        name = os.path.join(root, path)
        st = os.lstat(name)
        link = stat.S_ISLNK(st.st_mode)
        assert stat.S_IMODE(st.st_mode) == e['mode'], 'app mode differs'
        # an entry that is no link, in a real folder of the app, is in the app; any other is looked up whole
        if link or path.rpartition('/')[0] not in folders:
            assert Path(name).resolve().is_relative_to(top), 'app symlink escapes'
        if kind == 'file':
            assert stat.S_ISREG(st.st_mode) and st.st_size == e['bytes']
            assert (guest_sha(anchor, Path(name), e['bytes'])[0] if anchor else sha(Path(name))) == e['sha256']
        elif kind == 'directory':
            assert stat.S_ISDIR(st.st_mode)
            folders.add(path)
        elif kind == 'symlink':
            assert link and os.readlink(name) == e['target']
        else:
            raise ValueError('unknown app entry kind')
    return {'entries': len(entries), 'files_rehashed': sum(e['kind'] == 'file' for e in entries)}


# Exact HID role targets compiled into the provider under --hid-delivery-transport-refusal,
# including every file hid_delivery.m includes (read-only submitRuleChanges inspector).
# Observer implements only the boolean subscription / real Manager-store snapshot.
# Manager registers one complete deferring category per client as PENDING (hid_rule_registration.inc).
HID_SOURCE_PINS = {
    'hid_delivery.h': '7e8d09d84097157c4341a39dbb7ea78b2972bbdc9ec2717b86be8778bd453c6c',
    'hid_delivery.m': '198920ef066ed67f84427566993c6db9897a1ba544f72d213ff5bbdc829985ae',  # lab 3 0177 (CV_HID_TOLERANT, default off); lab 4 L4-0141 reopen (app-only)
    'hid_rule_inspector.inc': '58cbf6a3eeb16f966cac907223f09293b7d0b6c93a20bc05fbe535cb459919e5',
    'pinned-getters.inc': '0f9b0ce5ab518c9ab97f5c6d18da908bc9257241e213f10d808a7e4e2d5cccbe',
    'hid_rule_registration.inc': 'c063cbf292a98f1a27cf1f209f3d1fb19f60eaac5e10c3f49a426099adeab48f',
    'hid_observer.h': '845d038798e4ba19850d30432a990c5eb0a10884fc22fb8b8a0e672b280d50a6',
    'hid_observer.m': '4977376888da3dbc1382a558ff56fc6a1bff0f39d07c907c999a42a9358db01f',  # lab 3 0177 (CV_HID_TOLERANT, default off); lab 4 L4-0141 reopen (app-only)
}


KEYBOARD_SOURCE_PINS = {
    'keyboard_service.h': 'c289d3dd50e6323a38e20a8efc78842f5504f5d65609dffe8768369a5b4a00c0',
    'keyboard_service.m': '9fbdf3519f1dcb1e34307d3241ea7bd158e8a61051fa0a91b1594fd49fe7cf58',   # lab 4 L4-0141 reopen (app-only)
    'keyboard_store.h': '4f6f2602e819c7ccc433dd12ce0adba21932aef676cecfadf5a0e04c7430a8b5',
    'keyboard_store.c': '11c97179bfa901f49353ac7bffe555fd498755143ecb87564e14d6c167fd90a9',
}


BOOTSTRAP_EVIDENCE_DEFAULT = 16384


def bootstrap_evidence_files(value):
    if not (value.isascii() and value.isdigit()) or not 1 <= int(value) <= BOOTSTRAP_EVIDENCE_DEFAULT:
        raise argparse.ArgumentTypeError('an integer 1..16384 is required')
    return int(value)


def host_status_bar():
    # canon4.4: the status bar cellular, wifi and battery state from this Linux host, for the observer host data source.
    out = {'cellular_bars': None, 'wifi_bars': None, 'battery_percent': 100, 'battery_state': 0, 'source': {}}
    iface = None
    try:
        for line in Path('/proc/net/route').read_text().splitlines()[1:]:
            f = line.split()
            if len(f) > 3 and f[1] == '00000000' and int(f[3], 16) & 1:
                iface = f[0]
                break
    except (OSError, ValueError):
        pass
    if iface:
        net = Path('/sys/class/net') / iface
        try:
            state = (net / 'operstate').read_text().strip()
        except OSError:
            state = 'unknown'
        bars, quality = 3, None
        if (net / 'wireless').exists():
            try:
                for line in Path('/proc/net/wireless').read_text().splitlines()[2:]:
                    f = line.split()
                    if f and f[0].rstrip(':') == iface:
                        quality = float(f[2].rstrip('.'))
                        bars = 3 if quality >= 47 else 2 if quality >= 24 else 1
            except (OSError, ValueError, IndexError):
                pass
        if state in ('up', 'unknown'):
            out['wifi_bars'] = bars
        out['source']['network'] = {'default_route_iface': iface, 'operstate': state, 'wireless': (net / 'wireless').exists(),
                                    'link_quality': quality, 'shown_as': 'wifi'}
    else:
        out['source']['network'] = 'no default route: wifi off'
    modems = sorted(x.name for x in Path('/sys/class/net').glob('wwan*')) + sorted(x.name for x in Path('/dev').glob('cdc-wdm*'))
    if modems:
        out['cellular_bars'] = 4
    out['source']['cellular'] = {'modems': modems} if modems else 'no modem on the host: no service'
    batteries = []
    for d in sorted(Path('/sys/class/power_supply').glob('*')):
        try:
            if (d / 'type').read_text().strip() == 'Battery':
                batteries.append(d)
        except OSError:
            pass
    if batteries:
        b = batteries[0]
        try:
            out['battery_percent'] = int((b / 'capacity').read_text().strip())
            status = (b / 'status').read_text().strip()
            out['battery_state'] = 1 if status == 'Charging' else 2 if status == 'Full' else 0
            out['source']['battery'] = {'supply': b.name, 'status': status}
        except (OSError, ValueError):
            out['source']['battery'] = {'supply': b.name, 'unreadable': True}
    else:
        out['source']['battery'] = 'no battery on the host (mains power): full, unplugged'
    return out

# canon4.5 P67: content-addressed compile cache (--compile-cache DIR). A compile step's key is the sha256 of its
# whole argv (with this run's directory replaced by <RUN>) and of the compiler binary; the entry records every input
# file the compiler read (its -MD dependency list) with their sha256 and the object's sha256. A hit needs every
# recorded input to hash the same and the cached object to hash as recorded, and is copied byte for byte. Compiles run
# with -fdebug-compilation-dir=/run/ios-linux-lab-1000 so the object does not embed the per-launch working directory
# (MEASURED: -MD and the -o path do not change the object; the working directory does, through DWARF comp_dir).
CC_DEBUG_DIR = '-fdebug-compilation-dir=/run/ios-linux-lab-1000'
_CC_SHA = {}


def cc_sha(path):
    path = str(path)
    st = os.stat(path)
    key = (path, st.st_size, st.st_mtime_ns, st.st_ino)
    if key not in _CC_SHA:
        _CC_SHA[key] = sha(path)
    return _CC_SHA[key]


RUN_NAME = re.compile(r'\d{8}T\d{6}Z-[0-9a-f]{4}')   # launch.py prepare_run names it


def run_folders_check(out_root, name):
    """-> (run, control): the folders launch.py made for this run before the device's tree started (prepare_run), checked and
    used as they are: the run folder R/launch/r/<name> (fresh and empty) and the host-owned control folder
    R/control/<name>/, outside every guest write root (R/tmp, R/launch, R/arm-dnssd, R/dn-*). Each is a real directory
    (never a link) of this user with mode 0700, and so is R/control. The CLI writes relaunch requests and run.sh its teardown
    marker in the control folder; the runner reads them only there, never from RUN, which the device can write."""
    if not isinstance(name, str) or not RUN_NAME.fullmatch(name):
        raise SystemExit('--run-name must be the run name launch.py made (YYYYMMDDTHHMMSSZ-xxxx): %r' % (name,))
    out_root = Path(out_root)
    run, base = out_root / 'launch/r' / name, out_root / 'control'
    for path in (run, base, base / name):   # one descriptor per folder (no link on the way): checked and listed as the same one
        try:
            fd = guest_dir(out_root, path)
        except OSError as error:
            raise RuntimeError('%s: %s (launch.py makes it; never a link)' % (path, error.strerror)) from error
        try:
            st = os.fstat(fd)
            if st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700:
                raise RuntimeError('%s must be a directory of this user with mode 0700' % path)
            with os.scandir(fd) if path == run else contextlib.nullcontext(()) as entries:
                if any(entries):
                    raise RuntimeError('the run folder %s is not fresh' % run)
        finally:
            os.close(fd)
    return run, base / name


def dns_output_check(out_root, name):
    """-> (folder, identity): the DNS-SD daemon's output folder R/arm-dnssd/runs/<name>, made by launch.py (prepare_run) before the
    device's tree started: a real empty directory of this user with mode 0700. The identity is what serve.py's
    --preallocated-out-identity compares (serve.py preallocated_out_identity); the daemon creates nothing at the state's folders."""
    out = Path(out_root) / 'arm-dnssd/runs' / name
    try:
        st = os.lstat(out)
    except OSError as error:
        raise RuntimeError('%s: %s (launch.py makes it before the runner starts)' % (out, error.strerror)) from error
    if st.st_mode != stat.S_IFDIR | 0o700 or st.st_uid != os.getuid():
        raise RuntimeError('the DNS-SD output %s must be a directory of this user with mode 0700' % out)
    with os.scandir(out) as entries:
        if any(entries):
            raise RuntimeError('the DNS-SD output %s is not empty' % out)
    return out, {'device': st.st_dev, 'inode': st.st_ino, 'uid': st.st_uid, 'gid': st.st_gid, 'mode': st.st_mode}


WEBGL_VULKAN = ('libvulkan.so.1', 'libvulkan_lvp.so', 'lvp_icd.json')


def webgl_kit_file(path, owner=0):
    """webgl lane: whether PATH is a kit file the launch user cannot change: a regular file owned by root (OWNER: the tests'
    uid) that nobody else may write, every directory from / down owned by root (or OWNER), not a link and writable by
    nobody else (a root-owned sticky directory such as /tmp is allowed). The WebKit bridge checks the same with pinned
    descriptors (wkb_webgl.h wkb_webgl_kit_file)."""
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts:
        return False
    chain = [Path('/')] + [Path(*path.parts[:i]) for i in range(2, len(path.parts) + 1)]
    for i, part in enumerate(chain):
        try:
            st = os.lstat(part)
        except OSError:
            return False
        leaf = i == len(chain) - 1
        if not (stat.S_ISREG(st.st_mode) if leaf else stat.S_ISDIR(st.st_mode)) or st.st_uid not in (0, owner):
            return False
        if st.st_mode & 0o022 and not (not leaf and st.st_uid == 0 and st.st_mode & stat.S_ISVTX):
            return False
    return True


def webgl_setup(control, resource_view, additions, kit_home, *, overlay_source=None, overlay_digest=None, copy=None,
                msl_cache=None, uitest_target=False, kit_owner=0):
    """webgl lane (run.py --webgl; canon/stack/runner/tests/test_webgl.py): (env, record). WebKit's GPU helper loads the Indium
    Metal layer in its WebGL mode; the WebKit bridge in the app child (the UI process) reads the decision and every path once,
    from the receipt written here into this run's control folder CONTROL/webgl/ (host-owned, outside every guest write root),
    and checks them with pinned descriptors (runtime/linux-webkit-bridge/wkb_webgl.h). The layer and the Vulkan files are the
    kit's own runtime additions, named where the kit keeps them: the launch's additions tree (ADDITIONS, additions.verify) is
    STATE/derived/<name>, a copy the launch user owns (frostline_derive.py), so each file is taken from KIT_HOME/derive/<name>/
    files/resources/<relative> instead, a root-owned file under a root-owned chain (webgl_kit_file) with the sealed digest of
    the additions row; never the derived copy, the guest-writable prefix or its runtime-resources mount. A verified dev
    overlay layer is copied into CONTROL/webgl/ instead. The receipt and that copy are mode 0600: the bridge accepts a control
    file only when Landlock, not its mode, refuses to open it for writing. View-service jobs get the
    WebKit bridge without the receipt (the receipt's path reaches the app child only: FROSTLINE_CHILD_ENV_, launcher.c), so web
    sign-in and Safari sheets work and have no WebGL. Refused: a launch without the read-only view, a UI test's app under test
    (it gets the bridge as a job, without the receipt), a kit without the layer, and a kit whose additions are not root-owned
    (an uninstalled tree)."""
    if uitest_target:
        raise SystemExit("variant webgl: not wired for a UI test's app under test (the uitarget job gets the WebKit bridge "
                         'without the WebGL receipt); launch the app itself with webgl')
    mount = ((resource_view or {}).get('view_generation') or {}).get('mount') or {}
    if 'ro' not in str(mount.get('options') or '').split(','):
        raise SystemExit('variant webgl: needs the read-only resource view (this launch copied a writable runtime-resources '
                         'into the prefix); launch again once the view cache is admitted')
    rows = {r['relative']: r for r in (additions or {}).get('resources') or ()}
    need = ['usr/lib/libFrostlineIndiumMetal.dylib'] + ['usr/lib/frostline-vulkan/' + n for n in WEBGL_VULKAN]
    missing = ['/' + n for n in need if n not in rows]
    if missing:
        raise SystemExit('variant webgl: this kit does not provision the Indium Metal layer; the runtime additions lack '
                         + ', '.join(missing) + '. Install a kit built with lab 3 0249, or launch without webgl.')
    if not kit_home or not Path(kit_home).is_absolute() or not (additions or {}).get('directory'):
        raise SystemExit('variant webgl: needs an installed kit (FROSTLINE_HOME): the layer is loaded only from the kit\'s own tree')
    tree = Path(kit_home) / 'derive' / Path(additions['directory']).name / 'files/resources'
    kit = {n: tree / n for n in need}
    for n, source in kit.items():
        if not webgl_kit_file(source, kit_owner):
            raise SystemExit('variant webgl: the kit\'s %s is not a root-owned file under a root-owned folder chain (%s); WebGL '
                             'needs an installed kit (frostline update)' % (n, source))
        if hashlib.sha256(source.read_bytes()).hexdigest() != rows[n]['sha256']:
            raise SystemExit('variant webgl: the kit\'s %s differs from its sealed digest' % n)
    vulkan = kit['usr/lib/frostline-vulkan/lvp_icd.json'].parent
    assert all(kit['usr/lib/frostline-vulkan/' + n].parent == vulkan for n in WEBGL_VULKAN)
    folder = Path(control) / 'webgl'
    folder.mkdir(mode=0o700)
    if overlay_source is not None:
        layer = folder / 'libFrostlineIndiumMetal.dylib'
        digest = copy(overlay_source, layer, overlay_digest)
        os.chmod(layer, 0o600)
    else:
        layer = kit['usr/lib/libFrostlineIndiumMetal.dylib']
        digest = rows['usr/lib/libFrostlineIndiumMetal.dylib']['sha256']
    lines = ['frostline-webgl/1', 'layer=/Volumes/SystemRoot' + str(layer), 'vulkan_dir=' + str(vulkan)]
    if msl_cache:
        lines.append('msl_cache=' + str(msl_cache))
    receipt = folder / 'receipt'
    fd = os.open(receipt, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as f:
        f.write('\n'.join(lines) + '\n')
    env = {'FROSTLINE_CHILD_ENV_FROSTLINE_WK_WEBGL_RECEIPT': '/Volumes/SystemRoot' + str(receipt)}
    record = {'receipt': str(receipt), 'layer': str(layer), 'layer_sha256': digest, 'overlay': overlay_source is not None,
              'vulkan_dir': str(vulkan), 'vulkan': {n: rows['usr/lib/frostline-vulkan/' + n]['sha256'] for n in WEBGL_VULKAN},
              'msl_cache': msl_cache,
              'scope': "WebKit's GPU helper only; the device answers WebCore's and libANGLE-shared's own GOT slots for "
                       'MTLCreateSystemDefaultDevice (FROSTLINE_INDIUM_WEBGL=gpu-helper, runtime/indium-metal/fl_webgl.h)'}
    return env, record


def control_launch_write(control, argv, env, device_host):
    """lab 3 v163: the launch's program and environment for `frostline exec`, in the host-owned control folder (RUN/result.json
    keeps its copy for people and tools, but the device can rewrite it; exec reads only this one). #2169: and the device host."""
    tmp = control / '.launch.json.tmp'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump({'argv': list(argv), 'env': dict(env), 'device_host': bool(device_host)}, f)
    os.rename(tmp, control / 'launch.json')


STAGE_REAPS = 'stage-reaps.json'
# SEC-2595 F3: the one line a stage one writes (linux_child.c stage_reap_record), canonical: no padding, no leading zero
STAGE_REAP_LINE = re.compile(r'([1-9][0-9]{0,9}) (0|-?[1-9][0-9]{0,9}) ([0-9a-f]{1,8}) ([01])\n')


def note_generation_app(PI, receipt, root, gen):
    """SEC-2571 N2: add the app PID the device-written receipt names to GEN['apps'] (this generation's apps) once the kernel places
    it below ROOT, the generation's leader, and its kernel parent to GEN['stages'] when that parent's own parent is ROOT: the stage
    image a UIS launch runs the provider in, the only pid whose reap counts. True when it added an app. A reader of
    stage-reaps.json ties a stage image's end to an app only through this."""
    pid = PI.read_receipt(receipt)
    if pid is None or pid in gen['apps'] or len(gen['apps']) >= 64:
        return False
    with PI.Verified(pid, root) as v:
        if v.why is not None:
            return False
        stage = PI.ppid(pid)
        if stage not in (None, root) and stage not in gen['stages'] and PI.ppid(stage) == root and v.alive():
            gen['stages'].append(stage)
        gen['apps'].append(pid)
    return True


def stage_reap_take(proc):
    """the generation's stage-image reap (device_channel.stage_reap_fields): from the device host's E reply, or from the pipe a
    directly started stage one wrote, read once it has ended; None when stage one wrote none. SEC-2595 F3: the whole pipe is read,
    and only one canonical line with nothing after it is a reap (a writer that filled the pipe first leaves no record)."""
    fd = getattr(proc, 'stage_reap_fd', None)
    if fd is None:
        return getattr(proc, 'stage_reap', None)
    proc.stage_reap_fd = None
    data = b''
    try:
        while len(data) <= 512 and (chunk := os.read(fd, 513 - len(data))):
            data += chunk
    except OSError:   # EAGAIN: the pipe is drained
        pass
    finally:
        os.close(fd)
    m = STAGE_REAP_LINE.fullmatch(data.decode('ascii', 'replace')) if len(data) <= 512 else None
    return {'pid': int(m[1]), 'waited': int(m[2]), 'status': m[3], 'killed': int(m[4])} if m else None


def stage_reap_rows(control):
    """the host record's rows as the runner left them; [] for anything else (it is the runner's own file, in its own folder)"""
    try:
        fd = os.open(control / STAGE_REAPS, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return []
    try:
        rows = json.loads(os.read(fd, 1 << 20)).get('generations') if stat.S_ISREG(os.fstat(fd).st_mode) else None
    except (OSError, ValueError, AttributeError, RecursionError):
        rows = None
    finally:
        os.close(fd)
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def stage_reap_write(control, generation, leader, gen, reap=None):
    """SEC-2571 N2: GENERATION's row of the host record readers of "the render watchdog killed DisplayHost" use
    (frostline_runs.stage_reap), in the host-owned control folder: its leader, the app and stage pids the kernel placed below it,
    and once it has ended its stage image's reap as stage one recorded it. SEC-2595 F4: the row is written as soon as the
    generation runs an app, so a reader matches a pid to the newest generation that ran it, never to an older one's end. The
    `bootstrap-stage image` line in the app's stderr.log is the app's to write; this file is not."""
    rows = [r for r in stage_reap_rows(control) if r.get('generation') != generation][-63:]
    rows.append(dict(reap or {}, generation=generation, leader=leader, apps=list(gen['apps']), stages=list(gen['stages'])))
    tmp = control / ('.%s.tmp' % STAGE_REAPS)
    try:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        with os.fdopen(fd, 'w') as f:
            json.dump({'generations': rows}, f)
        os.rename(tmp, control / STAGE_REAPS)
    except OSError:   # a reader then names no watchdog kill: the safe side
        pass


def stage_reap_note(control, generation, PI, receipt, root, gen):
    """a watch pass: note the generation's app (note_generation_app) and, when it is new, write the generation's row at once, so a
    reader matches its pid to this generation before it ends"""
    if note_generation_app(PI, receipt, root, gen):
        stage_reap_write(control, generation, root, gen)


def stage_reap_save(control, generation, proc, gen):
    """the generation's end: its stage image's reap in its row, when stage one wrote one"""
    reap = stage_reap_take(proc)
    if reap is not None:
        stage_reap_write(control, generation, proc.pid, gen, reap)


def _load_watch_module():
    """Load canon/stack/tools/frostline_watch.py (repo or installed kit layout), or None."""
    return _load_tool('frostline_watch')


def _load_tool(name):
    """Load canon/stack/tools/NAME.py (repo or installed kit layout), or None."""
    here = PROVIDER_ENTRYPOINT.parent   # #1085 removed the module-level HERE; #1102's loader reads the provider file's own folder
    cands = [here.parents[1] / 'canon/stack/tools' / (name + '.py'),
             here.parents[2] / 'stack/tools' / (name + '.py')]
    if os.environ.get('FROSTLINE_HOME'):
        cands.insert(0, Path(os.environ['FROSTLINE_HOME']) / 'stack/tools' / (name + '.py'))
    for p in cands:
        if p.is_file():
            try:
                spec = importlib.util.spec_from_file_location(name + '_runner', p)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod
            except Exception:
                pass
    return None


def _poll_fds(fds, timeout_s):
    fds = [fd for fd in fds if fd is not None and fd >= 0]
    if not fds:
        if timeout_s is not None and timeout_s > 0:
            time.sleep(timeout_s)
        return []
    poller = select.poll()
    for fd in fds:
        poller.register(fd, select.POLLIN | select.POLLHUP | select.POLLERR)
    ms = None if timeout_s is None else max(0, int(timeout_s * 1000.0 + 0.999))
    try:
        return [fd for fd, _ in poller.poll(ms)]
    except InterruptedError:
        return []


def relaunch_take(control):
    """canon4.6 --relaunch-requests: the oldest CONTROL/frostline-relaunch-<n>.req (written by the frostline agent CLI into
    this run's host-owned control folder, lab 3 v163), renamed to .taken so it is used once. Returns its record or None."""
    reqs = sorted(control.glob('frostline-relaunch-*.req'), key=lambda p: p.name)
    for req in reqs:
        taken = req.with_suffix('.taken')
        try:
            os.rename(req, taken)
        except OSError:
            continue
        try:
            body = json.loads(taken.read_text() or '{}')
        except ValueError:
            body = {}
        return {'request': req.name, 'taken_wall': time.time(), 'body': body}
    return None


def wake_taken(control):
    """the core's word that a relaunch is about to follow (CONTROL/frostline-wake-*.req), which wakes a parked runner: read once"""
    for req in control.glob('frostline-wake-*.req'):
        with contextlib.suppress(OSError):
            req.unlink()


def relaunch_retry_due(control, generation, previous, ran_s, left_s):
    """A relaunched DisplayHost chain that dies at its start is started once more without a request, only while the
    relaunch call still waits (it leaves relaunch-over.g<N> when it ends): a later restart would be a generation no record
    names, and every screen read and input of the device would be refused until down + up."""
    return (generation > 1 and previous != 'auto-retry' and ran_s < 90 and left_s > 120
            and not (control / ('relaunch-over.g%d' % generation)).exists())


def relaunch_mldr_matcher(prefix, by_env):
    """mldr processes (Darwin images) of this launch's private prefix: the app, DisplayHost and its daemons. Selected when
    argv[0] is mldr and an argument names the prefix, or (lab 3 v120, L3-0429) when the process runs mldr and its environment
    holds exactly __mldr_vchroot=<prefix>, as killrun.py selects at `down` (L3-0299). A daemon's argv[0] is its Darwin path
    (cfprefsd, containermanagerd, trustd), so the argv test alone missed every daemon of an ended generation: they outlived
    their darlingserver and spun at ~100% CPU each in libkqueue's machport filter (canon 4.37 main lab, MEASURED).
    darlingserver and the Linux DNS-SD daemon are not mldr images and are never selected. FROSTLINE_RELAUNCH_SWEEP_VCHROOT=0:
    the argv test only, as before. by_env=False (a kept darlingserver, e.g. a device host whose jobs serve every generation):
    the argv test only, since those processes keep their server."""
    by_env = by_env and fl_switch('FROSTLINE_RELAUNCH_SWEEP_VCHROOT', '1') != '0'
    prefix_bytes = os.fsencode(prefix)
    wants = {b'__mldr_vchroot=' + prefix_bytes, b'__mldr_vchroot=' + os.fsencode(os.path.realpath(prefix))}

    def matches(pid):
        proc = Path('/proc') / str(pid)
        try:
            argv = (proc / 'cmdline').read_bytes().split(b'\0')
            if argv[0].endswith(b'/mldr') and any(prefix_bytes in a for a in argv[1:]):
                return True
            if by_env and os.readlink(proc / 'exe').endswith('/mldr'):
                return bool(wants.intersection((proc / 'environ').read_bytes().split(b'\0')))
        except OSError:
            pass
        return False

    return matches


def relaunch_survivors(pids, alive):
    for _ in range(20):
        pids = [pid for pid in pids if alive(pid)]
        if not pids:
            break
        time.sleep(0.05)
    return pids


def relaunch_unit_members(procs):
    procs.seek(0)
    members = {int(pid) for pid in procs.read().split()}
    if os.getpid() in members and os.environ.get('FROSTLINE_NSGUARD') == '1':
        members.discard(0)   # a walled device numbers its own processes, and the kernel lists the unit's others (its supervisor's) as 0
    if os.getpid() not in members or any(pid <= 0 for pid in members):
        raise ValueError('the process list does not identify this launch unit')
    return members


def relaunch_pidfd_alive(fd):
    poller = select.poll()
    poller.register(fd, select.POLLIN)
    return not poller.poll(0)


def relaunch_census_unavailable(generation, path, error):
    number = error.errno if isinstance(error, OSError) and error.errno is not None else errno.EINVAL
    notice = {'path': str(path), 'errno': number}
    generation['census_unavailable'] = notice
    print(f'frostline relaunch: leftover sweep stopped: cannot read the launch cgroup: {json.dumps(notice)}',
          file=sys.stderr, flush=True)


def relaunch_unit_sweep(path, matches, keep, start_ticks, generation):
    """Filter candidates by cgroup, then verify the launch prefix and pidfd identity before signalling."""
    # The unit list includes reparented daemons. Same-UID code can move PIDs between delegated units.
    with ExitStack() as pinned:
        signalled = {}
        try:
            with path.open() as procs:
                for pid in sorted(relaunch_unit_members(procs) - keep - {os.getpid()}):
                    with ExitStack() as candidate:
                        try:
                            fd = os.pidfd_open(pid)
                        except OSError:
                            continue
                        candidate.callback(os.close, fd)
                        if pid not in relaunch_unit_members(procs) or not relaunch_pidfd_alive(fd):
                            continue
                        ticks = start_ticks(pid)
                        if ticks is None or not matches(pid):
                            continue
                        if pid not in relaunch_unit_members(procs) or start_ticks(pid) != ticks or not relaunch_pidfd_alive(fd):
                            continue
                        try:
                            signal.pidfd_send_signal(fd, signal.SIGKILL)
                        except ProcessLookupError:
                            continue
                        except OSError:
                            pass  # report any still-live process as a survivor
                        pinned.enter_context(candidate.pop_all())
                        signalled[pid] = fd
        except (OSError, ValueError) as error:
            relaunch_census_unavailable(generation, path, error)
        return list(signalled), relaunch_survivors(list(signalled), lambda pid: relaunch_pidfd_alive(signalled[pid]))


def relaunch_sweep(prefix, by_env, device_pid, source_root, generation):
    matches = relaunch_mldr_matcher(prefix, by_env)
    try:
        path = TimePage.unit_procs()
    except (OSError, ValueError) as error:
        relaunch_census_unavailable(generation, '/proc/self/cgroup', error)
        return [], []
    if path is not None or os.environ.get('FROSTLINE_HOME') or os.environ.get('FROSTLINE_NSGUARD') == '1':
        if path is None:
            relaunch_census_unavailable(generation, '/proc/self/cgroup', OSError(errno.ENOENT, 'runner has no launch unit'))
            return [], []
        identity = pid_identity(source_root)
        keep = {device_pid, *identity.tree(device_pid)} if device_pid is not None else set()
        return relaunch_unit_sweep(path, matches, keep, identity.start_ticks, generation)

    # The direct source harness has no dedicated launch unit.
    leftover = [int(p) for p in os.listdir('/proc') if p.isdigit() and matches(int(p))]
    if device_pid is not None:
        keep = set(descendants(device_pid))
        leftover = [pid for pid in leftover if pid not in keep]
    for pid in leftover:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass

    def alive(pid):
        try:
            return (Path('/proc') / str(pid) / 'stat').read_text().rsplit(')', 1)[-1].split()[0] not in ('Z', 'X')
        except OSError:
            return False

    return leftover, relaunch_survivors(leftover, alive)


@cache
def pid_identity(source_root):
    return load('pid_identity', source_root / 'app-runner/pid_identity.py')


def early_children(args):
    """Whether DisplayHost starts its daemons and the app before its own initialization. Never the device host: it serves the
    registry and the device's jobs, and starts an app when this runner asks. Asked for early children it ran the app itself and
    never answered, and the whole device ended 30 s later (`up --dev --variant noservices`: with the services the registration
    wait drops the request, so only a device without them showed it)."""
    return bool(args.uis_initialization and not args.device_host)


def relaunch_flush_prefs(prefix, err):   # the kill ends cfprefsd with what its 10 s tick had not written: ask it to write now
    home = os.environ.get('FROSTLINE_HOME')   # as run.sh's `down`; the core waits 3 s at most, and nothing here stops the relaunch
    if home and os.environ.get('FROSTLINE_CFPREFS_FLUSH') != 'off':
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            err.write(b'frostline-prefs ' + subprocess.run([home + '/libexec/frostline-core', 'flush-prefs', os.environ.get(
                'FROSTLINE_STATE', ''), str(prefix)], stdin=subprocess.DEVNULL, capture_output=True, timeout=10).stdout[-300:])
            err.flush()


def relaunch_kill_app(prefix, root, source_root, record=None):
    """SIGKILL the app child that frames/client-pid.txt names, only when the kernel places it and its parent below ROOT (the
    launch's session leader, or a DeviceHost generation's leader verified over the private channel), through a pidfd opened before the check
    (lab 3 v163: the receipt and provider-stage-pid.txt are device-written; the stage receipt is no longer read). A renamed
    executable is still the app (lab 4 L4-0140). DisplayHost then returns from its child wait, stops its daemons and exits,
    ending this generation. Returns the PID, or None (the refusal is kept in RECORD['launch']['app_pid_refused'])."""
    pid, why = pid_identity(source_root).kill_receipt(Path(prefix) / 'frames/client-pid.txt', root)
    if why and record is not None:
        record['launch'].setdefault('app_pid_refused', []).append({'why': why, 'wall': round(time.time(), 3)})
    return pid


def app_only_start(prefix, relaunch, dev_app, dev_exe, record, root, source_root):
    """lab 4 L4-0141 (`frostline relaunch --app PATH --app-only`): the generation stays (DisplayHost, the FrontBoard host and its
    per-generation jobs); only the app process is replaced. Needs a device generation whose DisplayHost wrote frames/app-only.ready
    and a build in the app path this generation runs (the live slot), checked as `up` checks it (receipt sha256 + every byte).
    Writes frames/app-only.req, then kills the app by its exact PID: DisplayHost takes the request when the child's wait returns
    and spawns the same app again. Returns (state, new receipt or None); state 'refused: ...' means a normal (full) relaunch."""
    body, fr = relaunch.get('body') or {}, Path(prefix) / 'frames'
    if not (fr / 'app-only.ready').is_file():
        return 'refused: this generation\'s DisplayHost cannot replace its app (no frames/app-only.ready)', None
    rc_new = None
    if body.get('app_dir'):
        if str(Path(body['app']).resolve()) != str(Path(dev_app).resolve() if dev_app else ''):
            return 'refused: the build is not in the path this generation runs (%s)' % dev_app, None
        app, rc_new = relaunch_app_verify(body, record)
        icons_other_app(record, prefix)   # a build a person made, before the request that starts it
    for name in ('app-only.req', 'app-only.taken'):
        with contextlib.suppress(OSError):
            guest_unlink(guest_root(prefix), fr / name)
    if body.get('forget_scene'):
        guest_write(guest_root(prefix), fr / SCENE_FORGET, b'')
    guest_write(guest_root(prefix), fr / 'app-only.req', json.dumps({'request': relaunch['request'], 'taken_wall': relaunch['taken_wall']}))
    relaunch['killed_app_pid'] = relaunch_kill_app(prefix, root, source_root, record)
    if not relaunch['killed_app_pid']:
        with contextlib.suppress(OSError):
            guest_unlink(guest_root(prefix), fr / 'app-only.req')
        return 'refused: the app process could not be identified (client-pid.txt)', rc_new
    return 'requested', rc_new


def app_only_poll(prefix, relaunch):
    """lab 4 L4-0141: DisplayHost's frames/app-only.done once it has replaced the app killed for this request, else None"""
    try:
        done = json.loads(guest_read(guest_root(prefix), Path(prefix) / 'frames/app-only.done', 4096))   # launcher.c writes ~90 B
    except (OSError, ValueError):
        return None
    return done if isinstance(done, dict) and done.get('old') == relaunch.get('killed_app_pid') else None


# lab 3 v193: the warm-pool standby. A launch with --standby-claim
# boots everything up to the device host (kept darlingserver, DeviceHost and its device jobs), writes CONTROL/standby.ready and
# starts generation 1 only when `frostline up APP --warm` writes CONTROL/frostline-claim.req: the host-owned control folder, never
# the device's prefix. The first request is taken by rename and the runner never reads another (one claim per standby).
STANDBY_READY = 'standby.ready'
STANDBY_CLAIM = 'frostline-claim.req'
STANDBY_APPDATA = 'claim-appdata.json'   # run.sh saves the claimed app's home to this store at the end (it had none at boot)
STANDBY_SETTLE_AFTER_READY_S = 0.3   # lab 3 v198: quiet window after the pre-started generation's R (was the 1.5 s default)
STANDBY_BOOT = {}   # lab 3 v198: wall stamps of a standby's boot (launch.standby.boot), placed with the CLI's and the device host's


def standby_boot_mark(name):
    STANDBY_BOOT.setdefault(name, round(time.time(), 3))


def proc_start_wall(pid='self'):
    """lab 3 v198: wall time this process was exec'd (/proc stat starttime + btime), or None"""
    try:
        ticks = int(Path('/proc/%s/stat' % pid).read_text().rpartition(')')[2].split()[19])
        btime = next(int(line.split()[1]) for line in Path('/proc/stat').read_text().splitlines() if line.startswith('btime '))
        return round(btime + ticks / os.sysconf('SC_CLK_TCK'), 3)
    except (OSError, ValueError, IndexError, StopIteration):
        return None


def standby_settle(device, timeout_s=30.0, quiet_s=1.5):
    """the device host's process tree has stopped changing for QUIET_S (its device jobs are up): (processes, seconds)"""
    t0 = time.monotonic()
    last, since = None, t0
    while time.monotonic() - t0 < timeout_s:
        n = len(descendants(device.pid))
        now = time.monotonic()
        if n != last:
            last, since = n, now
        elif now - since >= quiet_s:
            break
        time.sleep(0.1)
    return last, round(time.monotonic() - t0, 3)


def standby_claim_timeline(sb, body, taken_wall):
    """lab 3 v196: the claim's phase timeline, in wall seconds since the CLI began the claim (the request's own t), so the
    CLI's stages and the runner's line up. cli_t0_mono maps the device host's mono_us log stamps onto the same axis."""
    t0 = body.get('t')
    if not isinstance(t0, (int, float)) or isinstance(t0, bool) or not 0 <= taken_wall - t0 < 3600:
        t0 = taken_wall
    timeline = sb['timeline'] = {'clock': 'wall s since the CLI claim began', 'cli_t0_mono': round(time.monotonic() - (time.time() - t0), 6),
                                 'taken': round(taken_wall - t0, 3)}

    def mark(name):
        timeline[name] = round(time.time() - t0, 3)
    return mark


def standby_claim_take(control):
    """the claim request renamed to .taken (used once), or None"""
    req = control / STANDBY_CLAIM
    taken = control / 'frostline-claim.taken'
    try:
        os.rename(req, taken)
    except FileNotFoundError:
        return None
    try:
        body = json.loads(taken.read_text() or '{}')
    except ValueError:
        body = {}
    return {'request': STANDBY_CLAIM, 'taken_wall': time.time(), 'body': body if isinstance(body, dict) else {}}


def standby_wait(control, device, bound_s, server_dead, watch_mod, teardown=None, pre=None):
    """block (inotify on the control folder) until the claim, a teardown (run.sh's CONTROL/teardown), the supervisor's idle
    expiry (CONTROL/standby.expire, lab 3 v194), the bound, a dead darlingserver, a dead device host or a dead standby
    generation. Returns (claim or None, why)."""
    teardown = teardown or control / 'teardown'
    watch = watch_mod.PathWatch([(control, watch_mod.IN_CREATE | watch_mod.IN_MOVED_TO)]) if watch_mod is not None else None
    t_end = time.monotonic() + bound_s
    try:
        while True:
            if watch is not None:
                # Clear old notifications before checking state so an arriving claim wakes the wait.
                watch.drain()
            if teardown.exists():
                return None, 'teardown'
            if (control / STANDBY_EXPIRE).exists():   # lab 3 v194 (F5): checked before the claim; the supervisor wrote it under the claim lock
                return None, 'idle expiry'
            claim = standby_claim_take(control)
            if claim is not None:
                return claim, 'claimed'
            if server_dead.is_set():
                return None, 'darlingserver died'
            if device.poll() is not None:
                return None, 'device host exited (%s)' % device.returncode
            if pre is not None and pre.poll() is not None:
                return None, 'standby generation exited (%s)' % pre.returncode
            left = t_end - time.monotonic()
            if left <= 0:
                return None, 'bound'
            if watch is not None:
                watch.wait(armed_timeout=min(left, 60.0))
            else:
                time.sleep(min(left, 0.5))
    finally:
        if watch is not None:
            watch.close()


# lab 3 v194: the standby generation. Generation 1 starts in the standby
# with no app identity (argv[2] a missing path, the identity keys unset) and stops, after DisplayHost and its FrontBoard host are
# up, on the private bind channel. The claim binds the app with the same lines a generation request would carry; a claim that
# needs any other generation-start line ends the standby generation and starts a fresh one (the v193 path).
STANDBY_EXPIRE = 'standby.expire'   # the supervisor's idle expiry of an unclaimed standby (host-owned CONTROL, like the claim)
STANDBY_UNBOUND = '/frostline-standby-unbound'
STANDBY_IDENTITY_KEYS = ('LINUX_DISPLAY_APP_BUNDLE_ID', 'LINUX_DISPLAY_UIS_CHILD_XPC_SERVICE_NAME', 'LINUX_UI_OBSERVER_BUNDLE')
STANDBY_BIND_ENV = frozenset(STANDBY_IDENTITY_KEYS) | {'LINUX_DISPLAY_DAEMONS', 'LINUX_DISPLAY_WAIT_READY', 'LINUX_DISPLAY_JOB_PREWARM', 'FROSTLINE_SECRET_ENV_FILE'}


def standby_generation_supported(source_root):
    """the sealed launcher this launch runs knows the bind channel (an older provider would ignore the standby line)"""
    try:
        return b'LINUX_DISPLAY_BIND_CHANNEL' in (Path(source_root) / 'arm-display/launcher.c').read_bytes()
    except OSError:
        return False


def standby_generation_lines(env):
    """generation 1 of a standby: no app. argv[2] names no file, so a provider that ignored the standby line runs no app."""
    return ['standby\t1', 'argv\t2\t' + STANDBY_UNBOUND] + ['unset\t' + k for k in STANDBY_IDENTITY_KEYS if k in env]


LAUNCH_ARGUMENTS_AT = 5   # in DisplayHost's argv: itself, mldr, the app's program, the socket and the prefix come first
LAUNCH_ARGUMENTS_MAX = 56   # argv 5 to 60: what a generation's request and a bind carry (launcher.c)


def language_arguments(language, locale):
    """the last arguments of every app this launch starts: its language"""
    return ['-AppleLanguages', '(' + language + ')', '-AppleLocale', locale] if language is not None else []


def standby_claim_arguments(body):
    """the launch arguments that a claim's `up` gives its app"""
    given = body.get('app_arguments') or []
    if not isinstance(given, list) or not all(isinstance(x, str) and not set(x) & set('\0\t\r\n') for x in given):
        raise RuntimeError('the claim names launch arguments that no line can carry')
    return given


def claimed_argument_lines(args, record):
    """the request lines that give every generation of a claimed phone its app's arguments: a phone starts with none, and the device host
    has only what the phone started with. In the order of a launch of its own: the caller's, then the language."""
    given = record.get('app_arguments_extra') if args.standby_claim else None
    if not given:
        return []
    words = [*given, *language_arguments(args.language, args.locale)]
    if len(words) > LAUNCH_ARGUMENTS_MAX:
        raise RuntimeError('the claim names %d launch arguments, %d fit' % (len(given), LAUNCH_ARGUMENTS_MAX - len(words) + len(given)))
    return ['argv\t%d\t%s' % (LAUNCH_ARGUMENTS_AT + i, x) for i, x in enumerate(words)]


def relaunch_argument_lines(S, lines):
    """the request lines for the arguments that the relaunch gives this one start of the app, after those the phone started with: the
    device host begins each generation from its own argv, so the next one is without them"""
    given = S.get('start_arguments')
    if not given:
        return []
    own = [int(line.split('\t', 2)[1]) for line in lines if line.startswith('argv\t')]
    at = max([LAUNCH_ARGUMENTS_AT + S['record']['launch'].get('app_arguments', 0), *(i + 1 for i in own)])
    if at + len(given) > LAUNCH_ARGUMENTS_AT + LAUNCH_ARGUMENTS_MAX:
        raise RuntimeError('the relaunch names %d launch arguments, %d fit' % (len(given), LAUNCH_ARGUMENTS_AT + LAUNCH_ARGUMENTS_MAX - at))
    return ['argv\t%d\t%s' % (at + i, x) for i, x in enumerate(given)]


def relaunch_argv(S, argv):
    """ARGV of a generation that this runner starts itself (a phone without a device host), with the same arguments behind its own"""
    return [*argv, *(line.split('\t', 2)[2] for line in relaunch_argument_lines(S, []))]


def claimed_secret_lines(args, launch_secrets):
    """the request line that names the --secret-env file to every generation of a claimed phone: the device host has only what the phone
    started with, and that was no file (a process of the waiting phone could have put one there)"""
    if not args.standby_claim or not (launch_secrets or {}).get('env'):
        return []
    return ['env\tFROSTLINE_SECRET_ENV_FILE=' + CHILD_SECRET_ENV]


def standby_bind_lines(lines):
    """(lines, None) when a pre-started generation can take all of LINES at bind (argv 2 and the app's arguments, the identity keys, the
    registration job and its wait), else (None, why): a fresh generation is needed"""
    for line in lines:
        kind, _, rest = line.partition('\t')
        if kind == 'argv' and (at := rest.split('\t', 1)[0]).isdigit() and (int(at) == 2 or int(at) >= LAUNCH_ARGUMENTS_AT):
            continue
        if kind in ('env', 'unset') and rest.split('=', 1)[0] in STANDBY_BIND_ENV:
            continue
        return None, 'the claim needs %r when the generation starts' % line[:120]
    return list(lines), None


def standby_bind_message(chan, timeout):
    """one message on the bind channel: (kind, fields); ('eof', []) when the generation closed it"""
    chan.settimeout(timeout)
    try:
        data = chan.recv(256)
    except (TimeoutError, OSError) as error:
        return 'error', [repr(error)]
    if not data:
        return 'eof', []
    parts = data.decode('ascii', 'replace').split()
    return (parts[0], parts[1:]) if parts else ('?', [])


def standby_bind_send(chan, lines, timeout=10.0):
    """send the claimed app's lines; returns (applied, refused) from the generation's B reply, or raises"""
    body = ('bind 1\n' + ''.join(line + '\n' for line in lines)).encode()
    if len(body) >= 65536:
        raise RuntimeError('standby bind is %d bytes (limit 65535)' % len(body))
    chan.settimeout(timeout)
    chan.send(body)
    kind, fields = standby_bind_message(chan, timeout)
    if kind != 'B' or len(fields) != 2:
        raise RuntimeError('the standby generation answered the bind with %r' % ((kind, fields),))
    applied, refused = map(int, fields)
    if refused or applied != len(lines):
        raise RuntimeError('standby bind applied %d of %d lines, refused %d' % (applied, len(lines), refused))
    return applied, refused


def standby_generation_end(device, pre, timeout=10.0):
    """no app for the standby generation: close the bind end (it exits without an app), then wait for it; the rest of the
    tree goes with the device host"""
    chan = getattr(device, 'bind', None)
    if chan is not None:
        try:
            chan.close()
        except OSError:
            pass
        device.bind = None
    if pre is None:
        return None
    try:
        return pre.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        pre.kill_tree()
        return pre.wait(timeout=timeout)


def standby_check_cancelled(control):
    if any((control / name).exists() for name in ('teardown', STANDBY_EXPIRE)):
        raise RuntimeError('the standby claim was cancelled')


@contextmanager
def standby_transition(control, claim_bound=None):
    """Serialize a claim's live changes with teardown publication on the control directory inode."""
    fd = os.open(control, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        standby_check_cancelled(control)
        if claim_bound is not None and time.time() >= claim_bound:
            raise RuntimeError('the standby claim reached its session bound')
        yield
    finally:
        os.close(fd)


DEMAND_PAGE, DEMAND_MAGIC = 'display.demand', 0x4d444c46   # 'FLDM'


def demand_check(w0, want, beat):
    """the demand page's check word (genuine_ca_output.m fldemand_check; canon/stack/tools/frostline_demand.py)"""
    h, m = 0xcbf29ce484222325, (1 << 64) - 1
    for w in (w0, want, beat):
        h ^= w
        h = (h * 0x9e3779b97f4a7c15) & m
        h ^= h >> 29
    return h


def demand_page_init(frames):
    """active-density r7: FRAMES/display.demand, the host's pixel requests to DisplayHost (render on demand: no software
    raster while nothing consumes pixels). A fresh page has no request and no lease. Seeded into every generation's frames/."""
    w0 = DEMAND_MAGIC | 1 << 32
    page = struct.pack('<QQQQ', w0, 0, 0, demand_check(w0, 0, 0)).ljust(4096, b'\0')
    fd = os.open(str(Path(frames) / DEMAND_PAGE), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o664)
    try:
        os.write(fd, page)
    finally:
        os.close(fd)


def standby_reset_frames(prefix, seeded):
    """The unbound generation ended. Its stage receipt and frames belong only to it."""
    frames = Path(prefix) / 'frames'
    remove_child_secret_files(prefix)   # metal-16 REV F1: never into an archive
    archive_dir(prefix, frames, 'frames.standby')
    guest_mkdir(guest_root(prefix), frames)
    for name, data in seeded.items():
        guest_write(guest_root(prefix), frames / name, data)
STANDBY_HOME_JOBS = {'securityd', 'trustd', 'containermanagerd'}
LAUNCHD_JOB_FILES = {'com.apple.Maps.mapspushd': 'com.apple.Maps.pushdaemon'}   # a job whose file has another name than its label


def jobs_started_with(own_cache, sharingd, jobs):
    """'<job>=<helper>' for each job that is started together with another one (LINUX_DISPLAY_JOB_COMPANIONS).

    pkd with sharingd, on an iOS with a library cache of its own: iOS 27.2's sharingd gathers the extensions of all apps when it starts, and asks pkd
    which of them are switched on; pkd needs 330 ms from its start to its first answer (MEASURED). Started together they lose no time to each other.
    It is not enough for the first share sheet: see first_extensions_ms. iOS 26.5 gathers nothing and waits for pkd's answer."""
    pkd = (jobs.get('com.apple.pluginkit.pkd') or {}).get('tag')
    return ['sharingd=' + pkd] if own_cache and sharingd and pkd else []


def job_pauses(own_cache):
    """Whether every service of the phone gets Swift's pauses at their right length (LINUX_DISPLAY_JOB_PAUSES, linux-uikit-mark/service_pauses.h), and not only
    the ones that an app's question brings: on an iOS with a library cache of its own. iOS 27.2's securityd rests with them between its questions
    for iCloud, and used a whole processor without (MEASURED). iOS 26.5's own services were never seen to need it and stay as they are."""
    return '1' if own_cache else ''


def first_extensions_ms(own_cache, sharingd):
    """How long the first share sheet waits, at the most, for the first extensions sharingd gathers (LINUX_DISPLAY_FIRST_EXTENSIONS_MS, linux-uikit-mark/
    first_extensions.h). iOS 27.2 makes a sheet's rows from what sharingd has gathered by then. MEASURED: about 0.3 s were missing, so the first sheet of a
    phone never had an app's extension. On a busy machine it took more than a second once in five. The wait ends with the first extension; the limit is for
    an iOS that names none. iOS 26.5: no wait."""
    return 4000 if own_cache and sharingd else 0


def jobs_started_again(standby_claim, trustd):
    """The daemons that come back when they have ended, as launchd brings them back (launcher.c, LINUX_DISPLAY_JOB_RELAUNCH_TAGS): after a clean
    end the next message starts them. trustd is one on every phone that has it. When it finds its list of revoked certificates
    damaged it leaves a mark and ends, with status 0, to make a new list at its next start; without that start every secure connection of
    the phone failed from then on (MEASURED). A claim from the warm pool stops the daemons that hold the home itself."""
    return sorted((STANDBY_HOME_JOBS | {'containermanagerd_system'} if standby_claim else set()) | ({'trustd'} if trustd else set()))


def standby_home_handles(pid, users):
    """File descriptions, mappings and cwd in the live home of a stopped process."""
    proc = Path('/proc') / str(pid)
    base = str(users)
    paths = [os.readlink(p) for p in (proc / 'fd').iterdir()]
    paths.append(os.readlink(proc / 'cwd'))
    with (proc / 'maps').open() as maps:
        paths.extend(parts[5] for line in maps if len(parts := line.rstrip().split(None, 5)) == 6)
    return {path for path in paths if path == base or path.startswith(base + '/') or path == base + ' (deleted)'}


def standby_job_program(pid, names=STANDBY_HOME_JOBS):
    try:
        argv = (Path('/proc') / str(pid) / 'cmdline').read_bytes().split(b'\0', 2)
    except (ProcessLookupError, FileNotFoundError):
        return None
    for arg in argv[:2]:
        name = os.path.basename(os.fsdecode(arg))
        if name in names:
            return name
    return None


def standby_threads_stopped(pid):
    try:
        for task in (Path('/proc') / str(pid) / 'task').iterdir():
            state = (task / 'stat').read_text().rsplit(')', 1)[1].split()[0]
            if state not in {'T', 'Z', 'X'}:
                return False
        return True
    except (FileNotFoundError, ProcessLookupError):
        return False


def standby_resume(fd):
    try:
        signal.pidfd_send_signal(fd, signal.SIGCONT)
    except ProcessLookupError:
        pass


def standby_prepare_home(anchor, home, profile_id, bundle_id):
    """the claimed app's empty folders in HOME in place of the standby profile's, by folder fd below ANCHOR (the guest write root):
    a link on the way is not followed; the folders it stopped are returned"""
    if profile_id != bundle_id:
        for relative in ('Library/Application Support/%s/RCTAsyncLocalStorage_V1', 'Library/Application Support/%s', 'Library/Caches/%s'):
            with contextlib.suppress(OSError), guest_parent(anchor, home / (relative % profile_id)) as (d, name):
                os.rmdir(name, dir_fd=d)
    refused = []
    for relative in ('Library/Caches/' + bundle_id, 'Library/Application Support/' + bundle_id + '/RCTAsyncLocalStorage_V1'):
        try:
            guest_mkdir(anchor, home / relative, parents=True, exist_ok=True)
        except OSError as error:
            refused.append({'path': relative, 'why': repr(error)[:200]})
    return refused


def standby_lsd_cache(args, record, app, source_root):
    """(folder, key) of the LaunchServices store with APP registered that a plain up of APP starts lsd from, or keeps (the lab 2 C58 rule,
    same key); None when it would do neither"""
    system = record.get('lsd_system_store') or {}
    daemon_logs = set((args.daemon_logs or '').split(','))
    if (not args.lsd_system_store or system.get('source') != 'cache' or not system.get('key') or not args.lsd_register_app
            or len((record.get('lsd_register_app') or {}).get('bundles') or ()) != 1 or {'lsprobe', 'lsregister', 'lsstall'} & daemon_logs):
        return None
    key = lsd_app_store_key(system['key'], app, source_root, user=not args.guest_root)
    return Path(args.lsd_system_store) / ('app-' + key), key


def standby_lsd_kept(args, record, app, source_root):
    """lab 3 v196: the files of the kept LaunchServices store that has APP registered, or []"""
    cache = standby_lsd_cache(args, record, app, source_root)
    return list(lsd_store_whole(cache[0])) if cache else []


LSD_UNWRITTEN, LSD_DISTRUSTED = 'com.apple.LaunchServices.dirty', 'com.apple.LaunchServices.error'


def lsd_store_again(args, record, app, source_root, prefix, helper):
    """before a later generation, when nothing of the one before runs: 'app' or 'system' when lsd starts from the kept store that has APP
    registered, or from the system's (the generation's HELPER registers APP then); None when it starts from its own folder. And whether a change
    was lost: lsd lays a mark at its first change and writes its store 1 s after the last one, to a new file that it renames, then takes the mark
    away. When it ends in between, the next lsd throws the whole store away and builds it anew, for 12 to 20 s in which the app waits for its
    registration (MEASURED: `up` came back 0.5 s after the registration, a relaunch at once took 14 s). The kept store holds all that a new
    `up` starts with, so it takes that one's place and the mark goes, in this order: cut short, lsd builds anew. A store that lsd
    distrusts (it ended while it opened it) is left to lsd."""
    groot, lsdb = guest_root(prefix), Path(prefix) / 'shared-resources/var/db/lsd'
    lost = guest_lstat(groot, lsdb / LSD_UNWRITTEN) is not None
    if guest_lstat(groot, lsdb / LSD_DISTRUSTED) is not None or not (lost or helper):
        return None, lost
    kept, used = standby_lsd_kept(args, record, app, source_root), 'app'
    if not kept and lost and helper and args.lsd_system_store and (key := (record.get('lsd_system_store') or {}).get('key')):
        cdir, used = Path(args.lsd_system_store) / key, 'system'
        kept = lsd_store_files(cdir) if (cdir / 'complete.json').is_file() else []
    if not kept:
        return None, lost
    lsd_store_stage(groot, lsdb, kept, user=not args.guest_root)
    guest_unlink(groot, lsdb / LSD_UNWRITTEN)
    return used, lost


def standby_lsd_keep(args, record, app, source_root, prefix):
    """a claim registers APP because no store was kept for it: keep this one, as a plain up of APP does (lsd_app_store_keep). Until then only a
    start without a warm phone kept one, and every claim of a new build registered it again (MEASURED: 0.75 s each time)."""
    cache = standby_lsd_cache(args, record, app, source_root)
    if cache is None or (cache[0] / 'complete.json').is_file():
        return False
    threading.Thread(target=lsd_app_store_keep, daemon=True, kwargs={'user': not args.guest_root},   # D355: the names that its lsd writes
                     args=(Path(prefix), Path(prefix) / 'shared-resources/var/db/lsd', *cache, str(Path(app).resolve()))).start()
    return True


LSD_STAGED = {}   # lsd's folder -> its store files as the runner last put them there: nothing that lsd has written (lsd_app_store_keep)


def lsd_store_stage(anchor, lsdb, kept, stage='', user=False):
    """copy the kept LaunchServices store files KEPT into lsd's folder LSDB, each as STAGE + its name (lab 3 v196: a standby stages
    them under names lsd never reads, '.claim-'; the frozen claim window renames them in). Returns [(staged, live)]. SEC-2525 F3:
    LSDB is in the device's prefix, so each copy is a new O_EXCL file made by the directory fd below ANCHOR and renamed over its
    name: a link or FIFO the guest left there is replaced, never written or chmodded through. D355: USER (a device at uid 501) gets
    each System file under lsd's user name for it (lsd_user_name), unless KEPT holds that name, and none under a System name: lsd
    at 501 does not open those, and the folder lies in the device's memory, 8.3 MiB for the pair."""
    pairs, names = [], {f.name for f in kept}
    try:
        for f in kept:
            live = lsd_user_name(f.name) if user else None
            if live in names:
                continue
            live = live or f.name
            staged = Path(lsdb) / (stage + live)
            with guest_parent(anchor, staged) as (d, name), open(f, 'rb') as src:
                tmp, fd = _guest_temp(d, name, mode=0o660)
                try:
                    os.fchmod(fd, 0o660)
                    with open(fd, 'wb') as out:
                        shutil.copyfileobj(src, out)
                    os.replace(tmp, name, src_dir_fd=d, dst_dir_fd=d)
                except BaseException:
                    with contextlib.suppress(OSError):
                        os.unlink(tmp, dir_fd=d)
                    raise
            pairs.append((staged, Path(lsdb) / live))
    except OSError:
        for staged, _live in pairs if stage else ():   # under names that lsd never reads: nobody else would take them away
            with contextlib.suppress(OSError):
                guest_unlink(anchor, staged)
        raise
    if not stage:
        LSD_STAGED[str(lsdb)] = lsd_guest_store(anchor, lsdb)
    return pairs


def stage_claim_home(anchor, users):
    """(the standby claim's staged copy of the home USERS, beside it, and its (st_dev, st_ino)): copied by guest_copytree below
    ANCHOR (links as links, nothing followed); the exchange takes only that folder"""
    staged = Path(users).parent / ('.claim-home-' + secrets.token_hex(8))
    guest_copytree(anchor, users, anchor, staged)
    st = guest_lstat(anchor, staged)
    return staged, (st.st_dev, st.st_ino)


STORE_TAKEN = ('home', 'home.old', 'geo-cache')   # what a start takes of an app's saved data (app_data_restore, geo_caches)
STORE_TICK_NS = 50_000_000   # two changes nearer to one another than this can bear the same time


def store_state(store):
    """what a start would take from the saved data in STORE, told by the marks that the system keeps of each entry: its name, kind, inode, size and
    the two times that every write moves. The same state is the same data. None where that cannot be told: something cannot be read, or changed
    so lately that another change could bear the same time."""
    out, newest, todo = hashlib.sha256(), 0, [name for name in STORE_TAKEN if os.path.lexists(os.path.join(store, name))]
    try:
        while todo:
            name = todo.pop()
            st = os.lstat(os.path.join(store, name))
            newest = max(newest, st.st_mtime_ns, st.st_ctime_ns)
            out.update(repr((name, st.st_mode, st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)).encode())
            if stat.S_ISDIR(st.st_mode):
                todo += [name + '/' + x for x in sorted(os.listdir(os.path.join(store, name)))]
    except OSError:
        return None
    return out.hexdigest() if newest < time.time_ns() - STORE_TICK_NS else None


def files_state(files):
    """FILES told as store_state tells them"""
    return [(f.name, st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns) for f, st in ((f, f.lstat()) for f in files)]


def standby_home_start(args, record, bundle_id, prefix, users, empty, seeded):
    """A warm phone is most often asked for the app it was started for. So it starts with what that app saved (--standby-store), as a start of the
    app itself does: the home and its caches are there before a process of the phone runs, and none has to be stopped for them later.
    EMPTY is the copy of the home without them, for a claim that this home does not fit (standby_home_fits). Returns what the claim needs to
    know, or None: then USERS is the empty home."""
    store = getattr(args, 'standby_store', None)
    if store is None:
        return None
    anchor, out = guest_root(prefix), {'store': str(store), 'bundle_id': bundle_id, 'state': store_state(store)}
    try:
        if out['state'] is None:
            raise RuntimeError('the saved data changes, or cannot be read')
        standby_prepare_home(anchor, users, bundle_id, bundle_id)
        out['app_data'] = app_data_restore(users, Path(store), seeded, prefix, staged=True,
                                           held=[HELD_CACHES['GeoServices'][1]] if args.map_store else [])
        if out['app_data']['restore'] != 'restored':
            raise RuntimeError('restore: %s' % out['app_data'].get('why', out['app_data']['restore']))
        if (cache := geo_cache_dir(args, store)) is not None:
            out['geo_cache'] = geo_caches(users, cache, left=(waits := []), base=args.map_store)
            if waits:   # written in the last seconds, so not copied yet
                raise RuntimeError('a cache is still being written')
        if store_state(store) != out['state']:
            raise RuntimeError('the saved data changed meanwhile')
        record['standby_home'] = {'home': 'saved', 'bundle_id': bundle_id, **{k: out['app_data'][k] for k in ('files', 'bytes', 'seconds')}}
        return out
    except Exception as error:   # noqa: BLE001 - a warm phone with the empty home, as one of an app that saved nothing
        record['standby_home'] = {'home': 'empty', 'why': repr(error)[:300]}
        guest_rmtree(anchor, users)
        guest_copytree(anchor, empty, anchor, users)
        return None


def standby_home_fits(home, body, bundle_id):
    """whether the HOME that the warm phone started with (standby_home_start) is the one that a start of the claimed app would make now"""
    return bool(home and body.get('app_data_store') == home['store'] and bundle_id == home['bundle_id'] and not body.get('clear_state')
                and store_state(home['store']) == home['state'])


def standby_exchange_home(users, staged, device, identity, restartable, anchor, control=None, marks=None, lsd_store=None,
                          claim_bound=None, staged_id=None):
    """Freeze the verified device tree so no hosted job can fork or reopen the old home during the exchange. MARKS (a callable
    taking a phase name) stamps the claim timeline: tree stopped, home holders exited, homes exchanged. STAGED None: the claim
    restores no saved home, nothing is exchanged. lab 3 v196: LSD_STORE ([(staged, live)] from lsd_store_stage) installs
    the claimed app's kept LaunchServices store in the same window: nothing can start lsd while the device host is stopped, and
    a running lsd (the device host's 60 s ui prewarm starts it in a standby left unclaimed) is stopped and relaunched with it, as
    a home holder is, so it boots from the store. The store and the homes are renamed by folder fd below ANCHOR (the guest write root),
    no folder on the way a link; STAGED is beside USERS and goes in only while it is the folder STAGED_ID ((st_dev, st_ino), noted
    when stage_claim_home made it). Returns (jobs stopped {pid: program}, seconds, whether the store went in)."""
    stopped = {}
    jobs = {}
    installed = False
    started = time.monotonic()
    mark = marks or (lambda _name: None)
    with ExitStack() as processes:
        rootfd = os.pidfd_open(device.pid)
        processes.callback(os.close, rootfd)
        deadline = started + 3
        while True:
            for pid in identity.tree(device.pid):
                if pid in stopped:
                    continue
                if pid == device.pid:
                    fd = rootfd
                else:
                    child = processes.enter_context(identity.Verified(pid, device.pid))
                    if child.why is not None:
                        continue
                    fd = child.pidfd
                try:
                    signal.pidfd_send_signal(fd, signal.SIGSTOP)
                except ProcessLookupError:
                    continue
                stopped[pid] = fd
                processes.callback(standby_resume, fd)
            live = {pid for pid, fd in stopped.items() if not select.select([fd], [], [], 0)[0]}
            if device.pid not in live:
                raise RuntimeError('the device host exited during the home exchange')
            if all(standby_threads_stopped(pid) for pid in live) and set(identity.tree(device.pid)) <= stopped.keys():
                break
            if time.monotonic() >= deadline:
                raise RuntimeError('the device tree did not stop for the home exchange')
            time.sleep(0.01)
        mark('tree_stopped')

        for pid in live if staged is not None else ():
            try:
                if not standby_home_handles(pid, users):
                    continue
            except (FileNotFoundError, ProcessLookupError):
                if select.select([stopped[pid]], [], [], 0)[0]:
                    continue
                raise
            program = standby_job_program(pid)
            if program not in restartable:
                raise RuntimeError('standby process %d still holds the app home and cannot be restarted' % pid)
            jobs[pid] = program
        if lsd_store:
            lsd = {pid for pid in live if standby_job_program(pid, {'lsd'}) == 'lsd'}
            installed = not lsd or 'lsd' in restartable
            if installed:
                jobs.update(dict.fromkeys(lsd, 'lsd'))
        if control is not None:
            standby_check_cancelled(control)
        for pid in jobs:
            signal.pidfd_send_signal(stopped[pid], signal.SIGKILL)
        deadline = time.monotonic() + 3
        for pid in jobs:
            if not select.select([stopped[pid]], [], [], max(0, deadline - time.monotonic()))[0]:
                raise RuntimeError('standby job %s did not release the app home' % jobs[pid])
        mark('holders_exited')
        transition = standby_transition(control, claim_bound) if control is not None else contextlib.nullcontext()
        with transition:
            if installed:
                for tmp, live_file in lsd_store:   # SEC-2525 F3: by descriptor below the guest root, no link followed
                    guest_rename(anchor, tmp, live_file)
                mark('lsd_store_installed')
            if staged is not None:
                # Both names stay valid even if the runner is stopped at this instruction.
                libc = ctypes.CDLL(None, use_errno=True)
                assert Path(staged).parent == Path(users).parent, staged
                with guest_parent(anchor, users) as (d, name):
                    st = os.stat(Path(staged).name, dir_fd=d, follow_symlinks=False)
                    if not stat.S_ISDIR(st.st_mode) or (st.st_dev, st.st_ino) != staged_id:
                        raise OSError(errno.ESTALE, 'the staged home is not the folder the claim staged', str(staged))
                    if libc.renameat2(d, os.fsencode(Path(staged).name), d, os.fsencode(name), 2) != 0:   # RENAME_EXCHANGE
                        error = ctypes.get_errno()
                        raise OSError(error, os.strerror(error), str(users))
                mark('exchanged')
    mark('resumed')
    return jobs, round(time.monotonic() - started, 3), installed


def standby_wait_home_jobs(device, identity, jobs, log, offset, timeout=8):
    """Until the device host has each stopped job's names back (display.c linux_display_job_reclaim). LOG (RUN/stderr.log) is read on
    from OFFSET by guest_lines. From then on a message to the job waits for its new process and is not lost on the old one's dead
    right, so the app need not wait for that process: it is started right after, or, when the job was up for a while (launcher.c
    daemon_end_of), by its next message. The old process has ended (standby_exchange_home saw it), so the new one finds the new home."""
    if not jobs:
        return []
    deadline = time.monotonic() + timeout
    remaining = list(jobs.values())
    replacements = []
    st = guest_lstat(log.parent, log)
    state = {'pos': offset, 'id': st and (st.st_dev, st.st_ino), 'carry': b''}
    while remaining and time.monotonic() < deadline and device.poll() is None:
        with contextlib.suppress(OSError):   # a log guest_lines refuses has no lines
            for line in (line for _, part in guest_lines(log.parent, log, state) for line in part):
                if time.monotonic() >= deadline:   # a log of 64 MiB of matching lines ends at the deadline too
                    break
                back = re.search(r'^linux-display job-reclaim owner=(\d{1,10}) ', line)
                if back and (tag := jobs.get(int(back[1]))) in remaining:
                    replacements.append({'job': tag, 'pid': None})
                    remaining.remove(tag)
                match = re.search(r'^linux-display job-relaunch tag=(\S+) .* pid=(\d+) ', line)
                idle = re.search(r'^linux-display job-idle tag=(\S+) .*\(next message launches it\)', line)
                if idle and (tag := idle[1].removesuffix('_system')) in remaining:
                    replacements.append({'job': tag, 'pid': None})   # no process until somebody asks it
                    remaining.remove(tag)
                if not match:
                    continue
                tag, pid = match[1].removesuffix('_system'), int(match[2])
                if tag in remaining and pid not in jobs and identity.why_refused(pid, device.pid) is None:
                    replacements.append({'job': tag, 'pid': pid})
                    remaining.remove(tag)
        if remaining:
            time.sleep(0.005)
    if remaining:
        raise RuntimeError('standby jobs did not relaunch: ' + ', '.join(remaining))
    return replacements


def standby_store_ok(store, bundle_id, state_root):
    """the claimed app's saved-data store must be STATE/appdata/<device>/<bundle id> (a real directory or not yet made). The claim
    names it from the host-owned control folder; `up --device auto` claims a slot's standby with the data of `default`."""
    try:
        store = Path(store)
        base = (Path(state_root) / 'appdata').resolve()
        if store.name != bundle_id or store.parent.parent.resolve() != base or store.parent.is_symlink():
            return False
        return not store.is_symlink() and (not store.exists() or store.is_dir())
    except (OSError, TypeError, ValueError):
        return False


# lab 2 C55: the device host. One provider image (DisplayHost with LINUX_DISPLAY_DEVICE_HOST=1) owns the bootstrap registry and
# the device jobs (lsd, the container managers, notifyd, ...) for the whole launch, on the kept darlingserver;
# every app generation is a DisplayHost chain it starts on request (PREFIX/device/gen-<n>.req) and whose registry looks the
# device jobs up in it. A relaunch then finds LaunchServices booted, its database clean and the app registered.
# lab 2 t116: pkd is a generation job, not a device job. It launches every plug-in (keyboard, share, document picker extensions)
# through RunningBoard, which each generation's DisplayHost serves; a device-host pkd kept the first generation's RunningBoard
# connection, so after `relaunch` it failed every plug-in launch ("RBSLaunchRequest error trying to launch plug-in ... 4099",
# MEASURED t116: custom keyboards typed in every first generation and in 0 of 8 relaunched ones; the globe advertised a
# keyboard that never came).
# securityd is a generation job too. Its keychain database is inside the app home and it holds it open: a device-host securityd
# outlived `relaunch --clear-state` (Maestro clearState / clearKeychain), which moves that home away, and kept serving the old
# keychain, so a signed-in app stayed signed in. Each generation's securityd opens the home that generation runs in.
DEVICE_HOST_TAGS = 'trustd,notifyd,containermanagerd,containermanagerd_system,installd,lsd,iconservicesagent'
def _ppid_map():
    out = {}
    for p in os.listdir('/proc'):
        if p.isdigit():
            try:
                out[int(p)] = int(open('/proc/%s/stat' % p).read().rsplit(')', 1)[1].split()[1])
            except (OSError, ValueError, IndexError):
                pass
    return out


def descendants(root):
    """root and every process below it (Linux parent links; setsid'd jobs included while their parent lives)."""
    pp, out, todo = _ppid_map(), [], [root]
    while todo:
        cur = todo.pop()
        out.append(cur)
        todo.extend(c for c, par in pp.items() if par == cur and c not in out)
    return out


DEVICE_CHANNEL = None   # lab 3 v160: device_channel.py, loaded with the device host
DEVICE_CURRENT = [None]   # lab 3 v160: the DeviceHost generation running now


YAMA_SCOPE = '/proc/sys/kernel/yama/ptrace_scope'


def ptrace_policy(path=YAMA_SCOPE):
    """core-438 (review of D253 P2): the Yama policy D253 relies on. 1: mldr grants ptrace to the checked server only.
    None (no Yama) or 0: same-user processes may trace every device process and mldr grants nothing (no protection).
    2 or 3: no exception works, so darlingserver could not read device memory: the launch is refused here."""
    try:
        with open(path) as f:
            scope = int(f.read().split()[0])
    except FileNotFoundError:
        return None
    except (OSError, ValueError, IndexError):
        scope = 9
    if scope not in (0, 1):
        raise RuntimeError('Yama ptrace_scope is %d: darlingserver could not read device memory; set kernel.yama.ptrace_scope=1' % scope)
    return scope


def ptracer_for(server_pid, server_path):
    """lab 3 v166 D253, D314: the __mldr_ptracer value for this generation's darlingserver, "PID:INODE" (INODE = the pidfs inode
    of a pidfd for it: one task, never reused while the system runs). mldr grants ptrace (Yama ptrace_scope 1) only to that
    task, which it finds by the pidfd alone: a device's /proc may be hidepid=invisible, and darlingserver runs outside the
    guard's Landlock domain, so mldr cannot see it there (#2134). The runner checks the server's identity here, outside every
    guest's domain: /proc/PID/exe must be the kit server (same device and inode), read while the pidfd holds the task and
    the task is still alive after the read (core-438, review of D253 P2), so the inode and the executable are one task's."""
    import select
    try:
        pidfd = os.pidfd_open(server_pid)
    except OSError as error:
        raise RuntimeError('darlingserver PID %d is not alive: %s' % (server_pid, error))
    try:
        want, got = os.stat(server_path), os.stat('/proc/%d/exe' % server_pid)
        if (got.st_dev, got.st_ino) != (want.st_dev, want.st_ino):
            raise RuntimeError('darlingserver PID %d does not run the kit server %s' % (server_pid, server_path))
        inode = os.fstat(pidfd).st_ino
        p = select.poll()
        p.register(pidfd, select.POLLIN)
        if p.poll(0):
            raise RuntimeError('darlingserver PID %d is not alive' % server_pid)
    except OSError as error:
        raise RuntimeError('darlingserver PID %d is not alive: %s' % (server_pid, error))
    finally:
        os.close(pidfd)
    return '%d:%d' % (server_pid, inode)


def generation_end_fds(proc):
    """([an fd that is readable once the generation has ended], [those of them the caller closes]): a device host's channel, or a
    pidfd of the runner's own child; both empty when there is none (the loop then looks every few seconds)"""
    if hasattr(proc, 'channel'):
        return [proc.channel.fileno()], []
    try:
        fd = os.pidfd_open(proc.pid)
    except (AttributeError, OSError, TypeError):
        return [], []
    return [fd], [fd]


def end_generation(proc, sig):
    """lab 3 v160: a DeviceHost generation by its pidfd and verified tree; any other launch by its own session"""
    if hasattr(proc, 'kill_tree'):
        proc.kill_tree(sig)
    else:
        os.killpg(proc.pid, sig)


def device_host_start(run, prefix, argv, env, tags, record, source_root, bind=False, standby=False):
    import socket
    global DEVICE_CHANNEL
    DEVICE_CHANNEL = load('device_channel', source_root / 'app-runner/device_channel.py')
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    # The CLI's hint that this session has a device host (relaunch --app / --app-only are offered). The runner alone decides:
    # it refuses those requests when it has no device host, so the device writing this file changes nothing. #1042 review
    # fix 2: P/device is no longer cleared (no host code reads it) and the hint is written without following links.
    hint = DEVICE_CHANNEL.write_host_hint(prefix)
    denv = dict(env, LINUX_DISPLAY_DEVICE_HOST='1', LINUX_DISPLAY_DEVICE_TAGS=tags,
                LINUX_DISPLAY_GENERATION_CHANNEL=str(theirs.fileno()))
    if standby:
        for key in (*STANDBY_IDENTITY_KEYS, 'LINUX_DISPLAY_WAIT_READY', 'XPC_SERVICE_NAME'):
            denv.pop(key, None)
        denv['LINUX_DISPLAY_DAEMONS'] = ':'.join(job for job in denv.get('LINUX_DISPLAY_DAEMONS', '').split(':')
                                                if (job.split('|') + ['', '', ''])[2] != 'lsregister')
    fds, bind_ours = [theirs.fileno()], None
    if bind:   # lab 3 v194 (Wave 2C r2): the standby generation's private bind channel (handed to generation 1 only)
        bind_ours, bind_theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        denv['LINUX_DISPLAY_BIND_CHANNEL'] = str(bind_theirs.fileno())
        fds.append(bind_theirs.fileno())
    out, err = (run / 'stdout.log').open('xb'), (run / 'stderr.log').open('xb')
    proc = subprocess.Popen(argv, stdout=out, stderr=err, env=denv, cwd=run, start_new_session=True, pass_fds=tuple(fds))
    out.close(); err.close(); theirs.close()
    if bind:
        bind_theirs.close()
    proc.channel, proc.bind = ours, bind_ours
    record['launch']['device_host'] = {'pid': proc.pid, 'tags': tags.split(','), 'requests': 'private channel (lab 3 v160)', 'hint': hint,
                                       'role': 'registry + device jobs for every generation (lab 2 C55)'}
    return proc


def device_generation(prefix, device, gen, lines):
    return DEVICE_CHANNEL.DeviceGeneration(device.channel, device.pid, gen, lines)


# lab 2 C58: the app's LaunchServices registration kept with the store. lsd writes an installer registration into its System store
# within ~1 s of the call (MEASURED lab 2 t20lsw1: System-*.csstore 4456448 -> 4485120 bytes as lsregister.ready appeared). The
# store saved after an app's registration is kept per (system store key, app path, Info.plist, executable), so a later launch of
# the same, unchanged app starts lsd from it and needs neither the registration helper nor its wait (4.0-6.8 s per cold launch,
# MEASURED t19). Any change to the app (path, Info.plist bytes, executable size/mtime/inode) is another key: registered again.
LSD_APP_STORE_SCHEMA = 'lsd-app-store/1'


def lsd_app_store_key(store_key, app, source_root, user=False):
    app = Path(app).resolve()
    info = app / 'Info.plist'
    st = (app / plistlib.loads(info.read_bytes())['CFBundleExecutable']).stat()
    # lab 2 C83: the registration helper's source is part of the key: what the helper registers (C83: the app's entitlements)
    # changes with it, so a store kept by an older helper is not reused
    helper = source_root / 'linux-ls-register/ls_register.m'
    return hashlib.sha256(json.dumps({'schema': LSD_APP_STORE_SCHEMA, 'store': store_key, 'app': str(app), 'info_plist': sha(info),
                                      'executable': [st.st_size, st.st_mtime_ns, st.st_ino],
                                      'helper': sha(helper) if helper.exists() else None,
                                      **({'user': 501} if user else {})}, sort_keys=True).encode()).hexdigest()[:24]   # D355: the user pair


def lsd_store_name(name):
    """lsd's own store names (System-com.apple.LaunchServices-<version>-v2.csstore and SystemDataOnly-System-...csstore, MEASURED
    ls14; at uid 501 com.apple.LaunchServices-... and SystemDataOnly-com.apple...., D355), not its temporaries (~).) nor any other
    name in the folder"""
    return name.startswith(('System-', 'SystemDataOnly-', 'com.apple.LaunchServices-')) and name.endswith('.csstore') and '~).' not in name


def lsd_user_name(name):
    """D355: the name lsd at uid 501 reads for the System store file NAME (MEASURED lab 5 x501: it opens SystemDataOnly-<n> and <n>,
    builds them for ~22 s without the app's registration when absent), else None"""
    return next((u + name[len(p):] for p, u in (('SystemDataOnly-System-', 'SystemDataOnly-'), ('System-', '')) if name.startswith(p)), None)


def lsd_system_name(name):
    """D355 F5: the System name of lsd's user store file NAME (lsd_user_name the other way), else None. A seed at 501 writes only
    these (MEASURED lab 10: nothing was kept, the next standby refused); the keeper keeps them under the System names."""
    return next((p + 'System-' + name[len(p):] for p in ('SystemDataOnly-', '') if name.startswith(p + 'com.apple.LaunchServices-')), None)


def lsd_store_files(lsdb):
    return sorted(f for f in Path(lsdb).glob('*.csstore') if lsd_store_name(f.name))


LSD_STORE_CAP = 64 << 20   # one store file; MEASURED 1.0-4.6 MB (System-*.csstore: lab 2 t20lsw1 4485120 B, lab 5 r32 hot set 4550656 B)
# what one save copies into the account's cache, else nothing: lsd writes two store files (the System and SystemDataOnly pair; INFERRED
# ~5.6 MB together); one that an older runner kept at 501 (D355) has 4 names (the pair, also under lsd's user names): 6 = one pair of room; 2 x LSD_STORE_CAP in all
LSD_STORE_COUNT, LSD_STORE_TOTAL_CAP = 6, 2 * LSD_STORE_CAP


def lsd_guest_store(anchor, lsdb):
    """[(name, size, mtime_ns)] of lsd's store files (lsd_store_name) in the guest folder LSDB, listed and lstat'd by the folder fd
    below ANCHOR, no link followed; None when it cannot be read"""
    try:
        d = guest_dir(anchor, lsdb)
    except OSError:
        return None
    try:
        return [(n, st.st_size, st.st_mtime_ns) for n in sorted(os.listdir(d)) if lsd_store_name(n)
                for st in [os.stat(n, dir_fd=d, follow_symlinks=False)]]
    except OSError:
        return None
    finally:
        os.close(d)


def lsd_store_save(anchor, lsdb, names, cdir, meta, rename=None, late=lambda: False):
    """copy lsd's store files NAMES from the guest folder LSDB (below ANCHOR) into the new cache folder CDIR (each as RENAME(name)
    when given), all of them or none:
    each read through guest_open by the folder fd, no further than its size at open, refused over LSD_STORE_CAP, past LSD_STORE_COUNT
    names or LSD_STORE_TOTAL_CAP bytes in all; a temp folder beside CDIR is renamed in once complete.json (META, the files' sha256) is
    written, and not at all when LATE() says then that the copy came too late"""
    tmp = cdir.parent / ('.%s.%s' % (cdir.name, os.urandom(6).hex()))   # no process number: two phones that number their own have the same
    try:
        if len(names) > LSD_STORE_COUNT:
            raise OSError(errno.EFBIG, 'more than %d store files' % LSD_STORE_COUNT, ' '.join(names))
        tmp.mkdir(parents=True, exist_ok=True)
        d, files, total = guest_dir(anchor, lsdb), {}, 0
        try:
            for name in names:
                fd, st = guest_open(d, name, Path(lsdb) / name)
                total += st.st_size
                kept = rename(name) if rename else name
                with open(fd, 'rb') as src, open(tmp / kept, 'xb') as out:
                    if st.st_size > LSD_STORE_CAP or total > LSD_STORE_TOTAL_CAP:
                        raise OSError(errno.EFBIG, 'larger than %d bytes (%d in all)' % (LSD_STORE_CAP, LSD_STORE_TOTAL_CAP), name)
                    digest, left = hashlib.sha256(), st.st_size
                    while left and (b := src.read(min(left, 1 << 20))):
                        digest.update(b)
                        out.write(b)
                        left -= len(b)
                    if left:
                        raise OSError(errno.EIO, 'shrank while copied', name)
                files[kept] = digest.hexdigest()
        finally:
            os.close(d)
        (tmp / 'complete.json').write_text(json.dumps({**meta, 'files': files, 'saved_wall': time.time()}, indent=1))
        if late():
            raise OSError(errno.ETIMEDOUT, 'the copy came too late', str(cdir))
        os.rename(tmp, cdir)
    except OSError:
        shutil.rmtree(tmp, ignore_errors=True)


LSD_STORES_LOCK_S = 2.0   # a copy takes well under a second


def flock_within(fd, wait_s):
    """take the lock of the open file or folder FD; BlockingIOError when another holds it for longer than WAIT_S (a runner that was stopped
    there): no launch waits for a cache"""
    end = time.monotonic() + wait_s
    while True:
        try:
            return fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if time.monotonic() >= end:
                raise
        time.sleep(0.02)


@contextmanager
def lsd_stores_lock(root):
    """one phone at a time looks whether ROOT, the folder of the kept stores, lacks one, throws away what is left of it and saves its own"""
    root.mkdir(parents=True, exist_ok=True)
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        flock_within(fd, LSD_STORES_LOCK_S)
        yield
    finally:
        os.close(fd)


# The seeded system store is shared by every later launch of every app on this runtime, so it holds nothing an app controls: on
# generation 1 of a seed launch the registration helper (--keep-wait) stamps LSD_BOOTED once lsd has booted, then waits for
# LSD_SYSTEM_KEPT (written by the host once the store is saved, or will not be, on every path), stamps LSD_REGISTERING and only
# then registers the bundles and writes lsregister.ready, which the app waits on as on every launch.
LSD_SYSTEM_KEPT, LSD_BOOTED, LSD_REGISTERING = 'lsd-system.kept', 'lsd-booted', 'lsd-registering'
LSD_KEEP_WAIT_S = 60   # the helper's bound on the marker: lsd's boot is behind it, and the store is stable within seconds (INFERRED)
LSD_KEEP_MARGIN_S = 5   # the copy and the marker before the launcher's first bound (a 64 MiB store copies in well under 1 s, INFERRED)


def lsd_system_store_seed(prefix, lsdb, key, cdir):
    """the record of a seed launch, taken before the device starts: when lsd's folder already holds store files (earlier guest
    code could have written them; from here on only this device's lsd does), nothing will be kept"""
    rec = {'source': 'seed', 'key': key, 'cache': str(cdir)}
    if lsd_guest_store(guest_root(prefix), lsdb) != []:
        rec['kept'] = 'not kept: the lsd folder held store files before the device started'
    return rec


def lsd_system_store_start(record, prefix, env, user=False):
    """generation 1 of a seed launch: (keeper thread, stop event, the generation's LINUX_DISPLAY_DAEMONS with --keep-wait on the
    registration helper), else None. A launch with no registration helper, with saved app data restored or with any name in lsd's
    folder keeps nothing (the reason in record['lsd_system_store'])."""
    rec, jobs = record.get('lsd_system_store') or {}, env.get('LINUX_DISPLAY_DAEMONS', '').split(':')
    if rec.get('source') != 'seed' or 'kept' in rec:
        return None
    # the saved home is restored after lsd_system_store_seed looked (app_data_restore, record['app_data']): a restore that ran, or any
    # name in lsd's folder now (listed by its fd, no link followed), keeps nothing; the next launch without saved data keeps the store
    restore, lsdb, held = (record.get('app_data') or {}).get('restore'), Path(prefix) / 'shared-resources/var/db/lsd', None
    with contextlib.suppress(OSError), ExitStack() as fds:
        fds.callback(os.close, d := guest_dir(guest_root(prefix), lsdb))
        held = os.listdir(d)   # apart from the keeper's copy, and no race: no app code runs between the two (it starts after)
    if restore not in (None, 'none saved'):
        rec['kept'] = 'not kept: saved app data was restored into this device (restore=%s)' % restore
        return None
    if held != []:
        rec['kept'] = "not kept: lsd's folder held files (or could not be listed) before generation 1 started"
        return None
    helper = [(j.split('|') + ['', '', ''])[2] == 'lsregister' for j in jobs]
    if not env.get('LINUX_DISPLAY_WAIT_READY', '').startswith('/frames/lsregister.ready:') or helper.count(True) != 1:
        rec['kept'] = 'not kept: no registration runs before the app'
        return None
    for name in (LSD_SYSTEM_KEPT, LSD_BOOTED, LSD_REGISTERING):   # no guest has run in this device yet
        guest_unlink(guest_root(prefix), Path(prefix) / 'frames' / name)
    secs, stop = int(env['LINUX_DISPLAY_WAIT_READY'].split(':')[1]), threading.Event()
    keeper = threading.Thread(target=lsd_system_store_keep, daemon=True, args=(Path(prefix), lsdb,
                              record, time.monotonic(), secs if 1 <= secs <= 120 else 30, stop, user))   # the launcher's clamp
    rec['helper_wait'] = '--keep-wait=%d' % LSD_KEEP_WAIT_S
    keeper.start()
    return keeper, stop, ':'.join(j + '|' + rec['helper_wait'] if h else j for j, h in zip(jobs, helper))


def lsd_store_drop(cdir):
    """remove a cache folder: renamed aside first, so a kill during the removal never leaves CDIR without complete.json"""
    aside = cdir.parent / ('.%s.drop.%s' % (cdir.name, os.urandom(6).hex()))
    with contextlib.suppress(OSError):
        os.rename(cdir, aside)
    shutil.rmtree(aside, ignore_errors=True)


def lsd_system_store_keep(prefix, lsdb, record, t0, bound_s, stop, user=False):
    """lab 2 L2-LS-0014: save lsd's seeded system store into its cache (RECORD['lsd_system_store']) once the helper stamped lsd's
    boot and the store has been unchanged for 3 looks 0.5 s apart, while no bundle is registered (no LSD_REGISTERING, no ready file,
    before the copy and after it) and no app can run: before BOUND_S (the launcher's first bound, counted from T0, before the
    generation started) less a margin, STOP not set (a later generation). Then the marker, on every path; the helper's own bound
    (LSD_KEEP_WAIT_S) covers a keeper that is gone. The outcome replaces the record's entry whole (a save() may be serialising it).
    D355 F5: a device at 501 (USER) seeds lsd's user names; they are kept under their System names (lsd_system_name)."""
    groot, frames, rec, out = guest_root(prefix), Path(prefix) / 'frames', record['lsd_system_store'], {}
    registered = lambda: any(guest_lstat(groot, frames / n) is not None for n in (LSD_REGISTERING, 'lsregister.ready'))  # noqa: E731
    seeded, main = (lsd_system_name, 'com.apple.LaunchServices-') if user else (lsd_user_name, 'System-')   # what this device's lsd seeds
    cdir, why, last, stable = Path(rec['cache']), 'not kept: lsd did not boot, or its store was not stable, before the app could start', None, 0
    try:
        while time.monotonic() - t0 < bound_s - LSD_KEEP_MARGIN_S:
            time.sleep(0.5)
            if stop.is_set() or registered():
                why = 'not kept: a later generation started first' if stop.is_set() else 'not kept: a bundle was registered first'
                break
            if guest_lstat(groot, frames / LSD_BOOTED) is None:
                continue
            cur = lsd_guest_store(groot, lsdb)
            if not cur or not any(n.startswith(main) for n, _, _ in cur):
                continue
            stable = stable + 1 if cur == last else 0
            last = cur
            if stable >= 3:
                def late():   # the app or a registration may have run meanwhile
                    return time.monotonic() - t0 > bound_s or registered() or stop.is_set()
                try:
                    with lsd_stores_lock(cdir.parent):   # two phones that start at once have both found none
                        if (cdir / 'complete.json').is_file():
                            why = 'not kept: saved by another launch'
                            break
                        lsd_store_drop(cdir)   # a folder left without complete.json would block every later save
                        lsd_store_save(groot, lsdb, [n for n, _, _ in cur if seeded(n)], cdir, {'key': rec['key']},   # D355: System names
                                       rename=lsd_system_name if user else None, late=late)
                        if (cdir / 'complete.json').is_file():   # and it stays: a phone that starts now may be reading it
                            why, out['saved_before_registration_ms'] = 'kept', round((time.monotonic() - t0) * 1000)
                        elif late():
                            why = 'not kept: a registration or the app could have run during the copy'
                        else:
                            why = 'not kept: the store could not be copied'
                except BlockingIOError:
                    why = 'not kept: another launch had the kept stores in hand'
                except OSError:
                    why = 'not kept: the store could not be copied'
                break
    finally:
        out['kept'] = why
        try:
            guest_write(groot, frames / LSD_SYSTEM_KEPT, why + '\n')
            out['marker_ms'] = round((time.monotonic() - t0) * 1000)
        except OSError as error:
            out['marker'] = 'not written: %r' % (error,)
        record['lsd_system_store'] = {**rec, **out}


LSD_KEEPING = {}   # the thread of each app store's keeper -> whether lsd is about to write what it waits for
LSD_KEEP_TRIES = 5   # copies in which lsd, or an app that can write its folder, changed a file meanwhile: then none is kept
LSD_END_S = 0.7   # the longest the runner's end waits for that: frostline_unit.end_runner gives the runner 1 s for its word


def lsd_keep_ends():
    """at this runner's end (its device still runs): a registration that lsd is about to write is kept first. lsd writes 1 s after the last
    change, so a `down` right after an `up` came before it, and every later start of that app registered it again (MEASURED: 0.3 s each)"""
    end = time.monotonic() + LSD_END_S
    while any(LSD_KEEPING.copy().values()) and time.monotonic() < end:
        time.sleep(0.01)


def lsd_app_store_keep(prefix, lsdb, adir, akey, app, deadline_s=900, user=False):
    """keep lsd's store once this launch's own registration finished (failed=0) and lsd has written it: it lays LSD_UNWRITTEN at its first
    change and takes it away when its files have their names, so a mark that was there after the registration and is gone says so. Where none
    was seen: changed since the launch began, then unchanged for 1.5 s. The first generation's ready file is frames/ (frames.g1/ after a relaunch).
    D355: lsd of a device at 501 (USER) writes its user names, and only those are in the folder (lsd_store_stage).
    When a relaunch put a kept store back (lsd_store_again), that generation's own registration counts, and what lsd wrote after it."""
    groot, main, me = guest_root(prefix), 'com.apple.LaunchServices-' if user else 'System-', threading.current_thread()
    unwritten = lambda: guest_lstat(groot, Path(lsdb) / LSD_UNWRITTEN) is not None  # noqa: E731
    start, last, stable, ready, marked, quick, tries = lsd_guest_store(groot, lsdb), None, 0, None, False, 0.0, 0
    t_end, staged, folders = time.monotonic() + deadline_s, LSD_STAGED.get(str(lsdb)), ('frames', 'frames.g1')
    try:
        while time.monotonic() < t_end:
            time.sleep(0.05 if marked and time.monotonic() < quick else 0.5)   # the mark stays for 1 s or more, so a look each 0.5 s sees it
            if LSD_STAGED.get(str(lsdb)) is not staged:
                staged, ready, marked, folders = LSD_STAGED[str(lsdb)], None, False, ('frames',)
                LSD_KEEPING[me] = False
            if ready is None:
                for frames in folders:
                    with contextlib.suppress(OSError):
                        ready = guest_read(groot, Path(prefix) / frames / 'lsregister.ready', 4096).strip()
                        break
                if ready is None:
                    continue
                if ready != b'failed=0':
                    return
            if unwritten():   # a change is to come
                quick = quick if marked else time.monotonic() + 5
                LSD_KEEPING[me] = marked = True
                last, stable = None, 0
                continue
            cur = lsd_guest_store(groot, lsdb)
            if not cur or cur in (start, staged) or not any(n.startswith(main) for n, _, _ in cur):
                LSD_KEEPING[me], last, stable = False, None, 0
                continue
            stable = stable + 1 if cur == last else 0
            last = cur
            if not marked and stable < 3:
                continue
            moved = []

            def late():   # lsd wrote again during the copy: one file of before and one of after are no store
                moved.extend([1] if unwritten() or lsd_guest_store(groot, lsdb) != cur else [])
                return bool(moved)
            lsd_store_save(groot, lsdb, [n for n, _, _ in cur], adir, {'schema': LSD_APP_STORE_SCHEMA, 'key': akey, 'app': app}, late=late)
            tries += 1
            if not moved or tries >= LSD_KEEP_TRIES:
                return
            LSD_KEEPING[me] = marked = False   # the mark of before says nothing about what is written now
            last, stable = None, 0
    finally:
        LSD_KEEPING.pop(me, None)


def _lsd_store_sums(cdir):
    """{file: sha256} of the kept store CDIR when they are those that its complete.json names, else None"""
    try:
        want = json.loads((cdir / 'complete.json').read_bytes())['files']
        files = {f: sha(f) for f in lsd_store_files(cdir)}
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return files if files and want == {f.name: d for f, d in files.items()} else None


def lsd_store_whole(cdir):
    """the files of the kept store CDIR and their sha256, as complete.json names them, else {}: a machine that lost its power right after a save
    can have the folder's name without the files' bytes. Such a folder goes, or no start would ever keep a whole one: a save replaces none.
    It is judged again under the lock, since another start may have put a whole one in its place"""
    if (files := _lsd_store_sums(cdir)) is not None or not os.path.lexists(cdir):
        return files or {}
    try:
        with lsd_stores_lock(cdir.parent):
            if (files := _lsd_store_sums(cdir)) is None:
                lsd_store_drop(cdir)
    except OSError:   # BlockingIOError: another start has the stores in hand. This one registers the app
        return {}
    return files or {}


def lsd_app_store_stage(anchor, lsdb, kept, system, user=False):
    """the app's kept store KEPT in lsd's folder, where the files of SYSTEM lie: True. Else False, and SYSTEM's are there again, whole: the
    cleanup may take a kept store away at any moment, and a pair of one file of each is no store"""
    try:
        lsd_store_stage(anchor, lsdb, kept, user=user)
    except OSError:
        lsd_store_stage(anchor, lsdb, system, user=user)
        return False
    return True


def device_app_key(env, app):
    """the registration key of a generation's app: its resolved .app directory (the launch's own app: the helper's argument)"""
    if app:
        return str(Path(app).resolve())
    for e in env.get('LINUX_DISPLAY_DAEMONS', '').split(':'):
        f = e.split('|')
        if f[2:3] == ['lsregister'] and len(f) > 3 and f[3].startswith('/Volumes/SystemRoot/'):
            return str(Path(f[3][len('/Volumes/SystemRoot'):]).resolve())
    return ''


def device_reg_key(env, app):
    """lab 4 L4-0140 (contract step 4): what a LaunchServices registration depends on: the bundle path plus its Info.plist and its
    extensions' Info.plists. The same path with another Info.plist set (a rebuild in the live slot) is registered again; an
    executable-only edit is not. Computed when the generation starts, so a later swap of the slot cannot be mistaken for it."""
    path = device_app_key(env, app)
    if not path:
        return path
    h = hashlib.sha256()
    for f in [Path(path) / 'Info.plist'] + sorted(Path(path).glob('PlugIns/*.appex/Info.plist')):
        try:
            h.update(str(f.relative_to(path)).encode() + b'\0' + f.read_bytes() + b'\0')
        except OSError:
            h.update(b'?')
    return path + '#' + h.hexdigest()[:16]


def relaunch_app_verify(body, record):
    """lab 4 L4-0140 (contract step 2): a relaunch --app build arrives as a staged dir (DIR/receipt.json + DIR/expanded/<Name>.app)
    with its receipt sha256; check both as `up` does before the generation starts. Returns (app path, receipt)."""
    d = Path(body['app_dir']).resolve(strict=True)
    assert sha(d / 'receipt.json') == body['receipt_sha256'], 'relaunch app receipt differs'
    rc = json.loads((d / 'receipt.json').read_text())
    assert rc['kind'] == 'frostline-generic-simulator-app-input', 'relaunch app receipt kind'
    app = d / 'expanded' / rc['app_name']
    assert str(app) == str(Path(body['app']).resolve()), 'relaunch app path differs from its receipt'
    t = time.monotonic()
    v = verify_app(app, rc)
    record['launch'].setdefault('relaunch_apps', []).append({'app': str(app), 'receipt_sha256': body['receipt_sha256'],
        'bundle_id': rc['bundle_id'], 'executable': rc['executable'], 'verify': v, 'verify_s': round(time.monotonic() - t, 3)})
    return str(app), rc


def device_requests(prefix, env, gen, app, registered):
    """generation <gen>'s request lines. app: None = the launch's own app, else another installed .app directory (relaunch
    --app): its executable and bundle id replace the launch's. An app this device has already registered (a finished
    frames.g*/lsregister.ready of an earlier generation) is in the device's lsd store: no registration helper, no wait.
    Otherwise the helper registers that app before it starts, as installd would."""
    lines = []
    if app is not None:
        info = plistlib.loads((Path(app) / 'Info.plist').read_bytes())
        bid, exe = info['CFBundleIdentifier'], info['CFBundleExecutable']
        assert not set(str(app)) & set(':|\n\t'), app
        lines.append('argv\t2\t%s' % (Path(app) / exe))
        for k in ('LINUX_DISPLAY_APP_BUNDLE_ID', 'LINUX_DISPLAY_UIS_CHILD_XPC_SERVICE_NAME', 'LINUX_UI_OBSERVER_BUNDLE'):
            if k in env:
                lines.append('env\t%s=%s' % (k, bid))
    if 'LINUX_DISPLAY_WAIT_READY' not in env:
        return lines
    jobs = [e for e in env.get('LINUX_DISPLAY_DAEMONS', '').split(':') if e]
    if device_reg_key(env, app) in registered:   # L4-0140: path + Info.plist set
        jobs = [e for e in jobs if (e.split('|') + ['', '', ''])[2] != 'lsregister']
        lines.append('unset\tLINUX_DISPLAY_WAIT_READY')
    elif app is not None:
        jobs = ['|'.join(f[:3] + ['/Volumes/SystemRoot' + str(app)] + f[4:]) if (f[2:3] == ['lsregister'] and len(f) > 3) else e
                for e, f in ((e, e.split('|')) for e in jobs)]
    else:
        return lines
    lines.append('env\tLINUX_DISPLAY_DAEMONS=' + ':'.join(jobs))
    return lines


# Services that an app of iOS waits for in every one of its starts, one after the other, before its first screen is there. They start with the
# app and boot beside it: Settings asked LaunchServices 0.7 s after it began, Spotlight 1.2 s and the icon service 1.3 s after, and stood
# still for 0.15, 0.33 and 0.18 s while they booted (MEASURED on 8 processors). A service of this list that the app would not ask for would
# only take its processors.
APP_EARLY_JOBS = {'com.apple.Preferences': ('com.apple.lsd', 'com.apple.searchd', 'com.apple.iconservices.iconservicesagent')}


def early_job_lines(lines, env, jobs):
    """the request line that starts them with the generation's app (launcher.c daemon_prewarm_app_launch): LINES names the app when it is
    not the launch's own. JOBS: the record's launchd jobs. A job that runs already, or that this launch does not host, is not started."""
    named = [x.partition('=')[2] for x in lines if x.startswith('env\tLINUX_DISPLAY_APP_BUNDLE_ID=')]
    bid = named[-1] if named else env.get('LINUX_DISPLAY_APP_BUNDLE_ID')
    tags = [jobs[j]['tag'] for j in APP_EARLY_JOBS.get(bid, ()) if (jobs.get(j) or {}).get('tag')]
    if not tags:
        return []
    others = [x for x in env.get('LINUX_DISPLAY_JOB_PREWARM', '').split(',') if x and x.split('@')[0] not in tags]
    return ['env\tLINUX_DISPLAY_JOB_PREWARM=' + ','.join(others + [t + '@+0' for t in tags])]


# SEC-H2: the runner is unconfined, as the account, and the guest may unlink, rename and symlink anything below its
# write roots (the run folder, a dn-* namespace), the prefix `p` and `p/frames` included. A write, create, rename or delete the runner
# makes there once a guest has run goes through these. ANCHOR is a write root itself (its parent is not guest-writable, so the guest
# cannot rename or replace it) and is opened by path; every component below it is opened O_NOFOLLOW from the one before, and the last
# name is used only through that directory fd, so a link the guest planted at any level never takes the call outside the root.
_GDIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def guest_root(prefix):
    """the write root that holds the device prefix (RUN/p, or p in a dn-* namespace)"""
    return Path(prefix).parent


def guest_dir(anchor, path, create=False):
    """an O_DIRECTORY fd of PATH, at or below ANCHOR, no component below ANCHOR a link (each made first when CREATE)"""
    anchor, path = Path(os.path.abspath(anchor)), Path(os.path.abspath(path))
    if not path.is_relative_to(anchor):
        raise OSError(errno.EXDEV, 'not below the guest write root %s' % anchor, str(path))
    fd = os.open(anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for part in path.relative_to(anchor).parts:
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, dir_fd=fd)
            fd, old = os.open(part, _GDIR, dir_fd=fd), fd
            os.close(old)
    except BaseException:
        os.close(fd)
        raise
    return fd


@contextmanager
def guest_parent(anchor, path, create=False):
    """(fd of PATH's directory as guest_dir gives it, PATH's name); the fd is closed on exit"""
    fd = guest_dir(anchor, Path(path).parent, create)
    try:
        yield fd, Path(path).name
    finally:
        os.close(fd)


def _guest_temp(d, name, flags=0, mode=0o666):
    tmp = '.%s.%s.tmp' % (name, secrets.token_hex(8))
    return tmp, os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC | flags, mode, dir_fd=d)


def guest_write(anchor, path, data, mode=0o666, parents=False):
    """replace PATH with DATA: a new O_EXCL temp beside it, renamed over the name by the directory fd, so a link, FIFO or file the
    guest left at the name is replaced, never written through. Returns the sha256 of the bytes written (the name is not read again)"""
    data = data.encode() if isinstance(data, str) else data
    with guest_parent(anchor, path, create=parents) as (d, name):
        tmp, fd = _guest_temp(d, name, mode=mode)
        try:
            with open(fd, 'wb') as f:
                f.write(data)
            os.replace(tmp, name, src_dir_fd=d, dst_dir_fd=d)
            return hashlib.sha256(data).hexdigest()
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp, dir_fd=d)
            raise


def guest_open(d, name, path):
    """(fd, fstat) of NAME in the guest folder fd D, opened O_NOFOLLOW|O_NONBLOCK (no link followed, no FIFO waited on), only when it is
    a regular file with one link owned by the folder's owner (frostline_runs._why_fd); else OSError"""
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=d)
    st = os.fstat(fd)
    why = ('not a regular file' if not stat.S_ISREG(st.st_mode) else 'hard-linked' if st.st_nlink != 1 else
           'owned by uid %d' % st.st_uid if st.st_uid != os.fstat(d).st_uid else None)
    if why:
        os.close(fd)
        raise OSError(errno.EINVAL, why, str(path))
    return fd, st


def guest_read(anchor, path, limit=1 << 20, tail=False):
    """PATH's bytes as guest_open allows it, no further than its size at open. Over LIMIT: OSError EFBIG, or with TAIL its last LIMIT"""
    with guest_parent(anchor, path) as (d, name):
        fd, st = guest_open(d, name, path)
        try:
            if st.st_size > limit and not tail:
                raise OSError(errno.EFBIG, 'larger than %d bytes' % limit, str(path))
            n = min(limit, st.st_size)
            return os.pread(fd, n, st.st_size - n)
        finally:
            os.close(fd)


def guest_digests(anchor, folder, start, limit, most):
    """[{path, bytes, sha256}] of the files named START* in the guest folder FOLDER, listed by its fd below ANCHOR (no more than MOST
    names) and each read through guest_read (a link, FIFO, hard link or a file over LIMIT bytes refused: OSError)"""
    d = guest_dir(anchor, folder)
    try:
        names = sorted(n for n in os.listdir(d) if n.startswith(start))
    finally:
        os.close(d)
    if len(names) > most:
        raise OSError(errno.EFBIG, 'more than %d files named %s*' % (most, start), str(folder))
    return [{'path': str(Path(folder) / n), 'bytes': len(b), 'sha256': hashlib.sha256(b).hexdigest()}
            for n in names for b in [guest_read(anchor, Path(folder) / n, limit)]]


def runtime_additions_after(additions, added, prefix):
    """additions.after for the runtime additions ADDED installed in PREFIX: the installed copy is read by folder fd below the guest
    write root (guest_read: a link, FIFO or hard link there is an OSError, never followed or waited on), at most its pinned size"""
    data = guest_read(guest_root(prefix), added['installed'], added['bytes'])
    return additions.after(added, installed_sha=hashlib.sha256(data).hexdigest())


GUEST_NAMES_MAX = 8192   # frames/ holds ~1,500 names at most (uis-* 1,025, ui-* ~100, status files, one gl-shaders-* per process)


def guest_names(anchor, path, most=GUEST_NAMES_MAX):
    """the sorted names in the guest folder PATH below ANCHOR, listed by its fd (no link followed); [] when it cannot be read or holds
    more than MOST names (the listing stops there: a flood of names costs a bounded read, never one string per name)"""
    try:
        fd = guest_dir(anchor, path)
    except OSError:
        return []
    try:
        with os.scandir(fd) as entries:
            names = [e.name for _, e in zip(range(most + 1), entries, strict=False)]
        return sorted(names) if len(names) <= most else []
    except OSError:
        return []
    finally:
        os.close(fd)


def gl_shader_names(anchor, frames):
    """the frames/gl-shaders-*.json the shader counters take: the first 256 by name, the only ones stat'd or read"""
    return [n for n in guest_names(anchor, frames) if n.startswith('gl-shaders-') and n.endswith('.json')][:256]


def guest_sha(anchor, path, limit):
    """(sha256, bytes) of the guest file PATH below ANCHOR, read through guest_open (a link, FIFO or hard link is an OSError, never a
    hash of what it names) no further than its size at open; over LIMIT bytes: OSError EFBIG"""
    with guest_parent(anchor, path) as (d, name):
        fd, st = guest_open(d, name, path)
    try:
        if st.st_size > limit:
            raise OSError(errno.EFBIG, 'larger than %d bytes' % limit, str(path))
        h, pos = hashlib.sha256(), 0
        while pos < st.st_size and (b := os.pread(fd, min(1 << 20, st.st_size - pos), pos)):
            h.update(b)
            pos += len(b)
        return h.hexdigest(), pos
    finally:
        os.close(fd)


GUEST_LINES_BUDGET = 64 << 20   # bytes of a guest log one guest_lines call reads on
GUEST_LINES_CHUNK = 1 << 20     # bytes split into lines at once: memory follows this, not the budget (all 64 MiB at once: 2.4 GiB)
GUEST_LINE_CAP = 64 << 10       # a line is kept to its first GUEST_LINE_CAP bytes (resident-worker shader.go: stderrLineMax)


def guest_lines(anchor, path, state, budget=GUEST_LINES_BUDGET):
    """yields (fresh, lines) a chunk at a time: the complete lines the guest file PATH below ANCHOR gained since the last call with
    STATE, read through guest_open GUEST_LINES_CHUNK bytes at a time, at most BUDGET bytes a call, none past its size at open
    (STATE['behind']: the budget stopped short of it). FRESH (first item only): another file than last time (another inode, or
    shorter), read from its start. \\n and \\r end a line, as shader.go reads it; a line is its first GUEST_LINE_CAP bytes. The
    unfinished last one waits in STATE['carry'] for the next call. A refused file is an OSError at the first item."""
    with guest_parent(anchor, path) as (d, name):
        fd, st = guest_open(d, name, path)
    try:
        fresh = state.get('id') != (st.st_dev, st.st_ino) or st.st_size < state['pos']
        if fresh:
            state.update(id=(st.st_dev, st.st_ino), pos=0, carry=b'')
        left = min(budget, st.st_size - state['pos'])
        state['behind'] = left < st.st_size - state['pos']
        while True:
            data = os.pread(fd, min(GUEST_LINES_CHUNK, left), state['pos']) if left > 0 else b''
            left, state['pos'] = left - len(data), state['pos'] + len(data)
            *lines, last = (state['carry'] + data).replace(b'\r', b'\n').split(b'\n')
            state['carry'] = last[:GUEST_LINE_CAP]
            yield fresh, [line[:GUEST_LINE_CAP].decode('utf-8', 'replace') for line in lines]
            fresh = False
            if not data or left <= 0:
                return
    finally:
        os.close(fd)


def guest_log(anchor, path, fresh=False, notes=None):
    """a binary append file of the run log PATH (stdout.log, stderr.log) for the app's next generation. FRESH: a new file (O_EXCL).
    Else the file there is reopened O_NOFOLLOW|O_NONBLOCK and kept only while it is a regular file of this user with one link; a link, FIFO,
    or directory is replaced by a new file renamed over the name, never followed, and that is noted in NOTES and as the new file's
    first line; a missing file is made (O_EXCL), with no note. .name is the path written to."""
    path = Path(path)
    with guest_parent(anchor, path) as (d, name):
        if fresh:
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o666, dir_fd=d)
            return open(str(path), 'ab', opener=lambda *_: fd)
        try:
            fd = os.open(name, os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=d)
        except OSError as error:
            was = errno.errorcode.get(error.errno, str(error.errno))
            if error.errno == errno.ENOENT:   # REV-2525 F5: not there yet (the server died before generation 1 opened it): no note
                with contextlib.suppress(FileExistsError):   # one made since is the guest's: replaced below
                    fd = os.open(name, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o666, dir_fd=d)
                    return open(str(path), 'ab', opener=lambda *_: fd)
        else:
            st = os.fstat(fd)
            if stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_nlink == 1:   # SEC-2525 L1: no hard link either
                os.set_blocking(fd, True)
                return open(str(path), 'ab', opener=lambda *_: fd)
            os.close(fd)
            was = 'mode=%o,uid=%d,links=%d' % (st.st_mode, st.st_uid, st.st_nlink)
        tmp, fd = _guest_temp(d, name, os.O_APPEND)
        try:
            os.replace(tmp, name, src_dir_fd=d, dst_dir_fd=d)
            kept = name
        except OSError:
            kept = tmp   # a directory at the name: the log goes on in the temp file
        note = 'frostline-guest-log-replaced name=%s was=%s kept=%s' % (name, was, kept)
        os.write(fd, (note + '\n').encode())
        if notes is not None:
            notes.append(note)
        return open(str(path.parent / kept), 'ab', opener=lambda *_: fd)


def guest_unlink(anchor, path):
    """remove the name PATH (a missing one is fine); a link there is removed, not followed"""
    with contextlib.suppress(FileNotFoundError), guest_parent(anchor, path) as (d, name):
        os.unlink(name, dir_fd=d)


def guest_rmtree(anchor, path):
    """remove the directory tree PATH by descriptor (shutil's fd walk; a link at PATH is refused, links below it are removed)"""
    with contextlib.suppress(FileNotFoundError), guest_parent(anchor, path) as (d, name):
        shutil.rmtree(name, dir_fd=d)


def guest_rename(anchor, src, dst, parents=False):
    with guest_parent(anchor, src) as (s, sname), guest_parent(anchor, dst, create=parents) as (d, dname):
        os.rename(sname, dname, src_dir_fd=s, dst_dir_fd=d)


def guest_mkdir(anchor, path, parents=False, exist_ok=False, mode=0o777):
    with guest_parent(anchor, path, create=parents) as (d, name):
        try:
            os.mkdir(name, mode, dir_fd=d)
        except FileExistsError:
            if not exist_ok or not stat.S_ISDIR(os.stat(name, dir_fd=d, follow_symlinks=False).st_mode):
                raise


def guest_symlink(anchor, target, path, parents=False):
    with guest_parent(anchor, path, create=parents) as (d, name):
        os.symlink(target, name, dir_fd=d)


def _guest_copy_meta(src, dst, st, name=None):
    """REV-2525 F6: what shutil.copy2/copystat kept: the extended attributes (Darling's Darwin xattrs) and the times, by descriptor
    (SRC and DST are file or directory fds; with NAME, the link NAME in those directories, times only). Best effort, as copystat."""
    if name is None:
        with contextlib.suppress(OSError):
            for key in os.listxattr(src):
                with contextlib.suppress(OSError):
                    os.setxattr(dst, key, os.getxattr(src, key))
    with contextlib.suppress(OSError, NotImplementedError):
        if name is None:
            os.utime(dst, ns=(st.st_atime_ns, st.st_mtime_ns))
        else:
            os.utime(name, ns=(st.st_atime_ns, st.st_mtime_ns), dir_fd=dst, follow_symlinks=False)


def guest_copytree(src_anchor, src, anchor, dst):
    """copy the tree SRC into the new directory DST by descriptor: directories, regular files (with their mode) and links as links,
    with their times and extended attributes, nothing followed, anything else skipped"""
    def walk(s, d):
        for entry in os.scandir(s):
            st, name = entry.stat(follow_symlinks=False), entry.name
            if stat.S_ISLNK(st.st_mode):
                os.symlink(os.readlink(name, dir_fd=s), name, dir_fd=d)
                _guest_copy_meta(s, d, st, name)
            elif stat.S_ISDIR(st.st_mode):
                os.mkdir(name, stat.S_IMODE(st.st_mode) | 0o700, dir_fd=d)
                with ExitStack() as fds:
                    s2 = os.open(name, _GDIR, dir_fd=s)
                    fds.callback(os.close, s2)
                    d2 = os.open(name, _GDIR, dir_fd=d)
                    fds.callback(os.close, d2)
                    walk(s2, d2)
                    _guest_copy_meta(s2, d2, st)   # after its entries, which change its times
            elif stat.S_ISREG(st.st_mode):
                i = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=s)
                with open(i, 'rb') as fi, open(os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                                                       stat.S_IMODE(st.st_mode), dir_fd=d), 'wb') as fo:
                    shutil.copyfileobj(fi, fo)
                    fo.flush()
                    _guest_copy_meta(fi.fileno(), fo.fileno(), st)
    with guest_parent(anchor, dst) as (d, name):
        os.mkdir(name, dir_fd=d)
        with ExitStack() as fds:
            s2 = guest_dir(src_anchor, src)
            fds.callback(os.close, s2)
            d2 = os.open(name, _GDIR, dir_fd=d)
            fds.callback(os.close, d2)
            walk(s2, d2)


def guest_lstat(anchor, path):
    """os.lstat of PATH, or None when it (or a directory above it, below ANCHOR) is missing or a link"""
    try:
        with guest_parent(anchor, path) as (d, name):
            return os.stat(name, dir_fd=d, follow_symlinks=False)
    except OSError:
        return None


def guest_tree(anchor, top):
    """[(path below TOP, a link's target | None for a folder | a file's bytes)] of the tree TOP, sorted, walked by folder fd below
    ANCHOR: a link is listed, never followed, and nothing below it is taken; a file is read as guest_open allows it"""
    out = []

    def walk(d, rel):
        for name in os.listdir(d):
            st = os.stat(name, dir_fd=d, follow_symlinks=False)
            if stat.S_ISLNK(st.st_mode):
                out.append((rel / name, os.readlink(name, dir_fd=d)))
            elif stat.S_ISDIR(st.st_mode):
                out.append((rel / name, None))
                sub = os.open(name, _GDIR, dir_fd=d)
                try:
                    walk(sub, rel / name)
                finally:
                    os.close(sub)
            else:
                fd, fst = guest_open(d, name, rel / name)
                try:
                    out.append((rel / name, os.pread(fd, fst.st_size, 0)))
                finally:
                    os.close(fd)
    d = guest_dir(anchor, top)
    try:
        walk(d, Path())
    finally:
        os.close(d)
    return sorted(out, key=lambda e: e[0])


def guest_readlink(anchor, path):
    """the target of the link PATH, read by its folder's fd as guest_parent opens it; None when it is not a link or is missing, or a folder above it is"""
    try:
        with guest_parent(anchor, path) as (d, name):
            return os.readlink(name, dir_fd=d)
    except OSError:
        return None


def prefix_identity(prefix):
    """(st_dev, st_ino) of the prefix directory, read without following a link"""
    st = guest_lstat(guest_root(prefix), prefix)
    return None if st is None or not stat.S_ISDIR(st.st_mode) else (st.st_dev, st.st_ino)


KEEP_GENERATIONS = 2   # lab 4 t127: archived generations kept whole (the one just left and the one before it)
KEPT_OF_A_START = ('lsregister.ready', 'frame-budget.events')   # what is still read of an older frames folder: lsd_app_store_keep; frame_budget
_ARCHIVE_IDS = {}      # (prefix, 'frames.g3' | 'Users/runner.g3' | 'Users/runner.g3.reset') -> (st_dev, st_ino), noted when the runner archived it
_ARCHIVE_LOCK = threading.Lock()
_PRUNE_LOCK = threading.Lock()   # a prune pass and the choice and copy of a state_from source never overlap


def _note_archive(prefix, rel):
    """remember which directory `rel` under prefix is, now, while the runner itself has just made it. A prune pass later touches only
    a directory that is still that one: the prefix is writable by the guest, which could swap an archive for a link or another folder."""
    st = guest_lstat(guest_root(prefix), Path(prefix) / rel)
    if st is None or not stat.S_ISDIR(st.st_mode):
        return False
    with _ARCHIVE_LOCK:
        _ARCHIVE_IDS[(str(prefix), rel)] = (st.st_dev, st.st_ino)
    return True


def archive_dir(prefix, src, rel):
    """rename the directory src to prefix/rel (a generation's frames or app home) and note its identity: only the directory that was
    renamed counts, so the identity is taken from src before the rename and checked against rel after it"""
    root = guest_root(prefix)
    before = guest_lstat(root, src)
    guest_rename(root, src, Path(prefix) / rel)
    after = guest_lstat(root, Path(prefix) / rel)
    if before and after and stat.S_ISDIR(before.st_mode) and (before.st_dev, before.st_ino) == (after.st_dev, after.st_ino):
        with _ARCHIVE_LOCK:
            _ARCHIVE_IDS[(str(prefix), rel)] = (after.st_dev, after.st_ino)


def _open_archive(base_fd, prefix, rel):
    """(parent_fd, name, fd) of the archive `rel` under the prefix directory base_fd, every component opened without following a
    link, and only when it is the directory noted at rotation; else None. The caller closes the descriptors."""
    ident = _ARCHIVE_IDS.get((str(prefix), rel))
    if ident is None:
        return None
    parts = rel.split('/')
    parent = os.dup(base_fd)
    try:
        for part in parts[:-1]:
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
            os.close(parent)
            parent = nxt
        fd = os.open(parts[-1], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
    except OSError:
        os.close(parent)
        return None
    st = os.fstat(fd)
    if (st.st_dev, st.st_ino) != ident:
        os.close(fd)
        os.close(parent)
        return None
    return parent, parts[-1], fd


def _rm_contents(fd, device, keep=()):
    """unlink what is in the directory fd without following a link and without leaving its filesystem, all but the names KEEP in it.
    Returns the bytes freed."""
    freed = 0
    with os.scandir(fd) as it:
        names = [e.name for e in it]
    for name in names:
        if name in keep:
            continue
        try:
            st = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISDIR(st.st_mode):
                if st.st_dev != device:
                    continue
                child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
                try:
                    cst = os.fstat(child)
                    if (cst.st_dev, cst.st_ino) != (st.st_dev, st.st_ino):
                        continue
                    freed += _rm_contents(child, device)
                finally:
                    os.close(child)
                os.rmdir(name, dir_fd=fd)
            else:
                os.unlink(name, dir_fd=fd)
                freed += st.st_size
        except (OSError, RecursionError):   # the latter: an app can nest its folders deeper than Python follows
            pass
    return freed


def prune_old_generations(prefix, generation, keep=KEEP_GENERATIONS):
    """lab 4 t127: a relaunch archives the generation it leaves as Users/runner.g<N> (the app's home) and frames.g<N>, on the
    device's prefix tmpfs (3.6 GB). Nothing reads the old homes (minus the device's data: carry_device_data), so 40 relaunches of one
    session (a CI suite: MEASURED 11 relaunches = +790 MB, 55-72 MB of home and 18 MB of frames each) filled it, and the app's
    writes failed with "No space left on device" 22-24 minutes in. Generations older than KEEP lose their app home.

    Of the frames folders the one just left stays whole; an older one loses all that is in it but two small files
    (KEPT_OF_A_START): whether its app was registered, and when its screen was paced, which `status` and a recording that runs over
    relaunches add up over all starts. Only its *.rgba went before, and what stayed filled a device after 109 starts, 25 to 54 MB
    each (a browser view's feed alone, scene.fls1, is up to 32 MB). The folder stays, because frostline counts them to know the live generation.

    Retention contract: the archived homes of the last KEEP generations stay; an older one is deleted at the first prune pass after a
    relaunch, so a `state_from` source must not be an archived home older than that (it is copied under the same lock as the pass runs
    under, so a copy is whole or refused, never half of a home being deleted).

    The prefix is writable by the guest. Only the directories noted when the runner archived them (archive_dir) are touched, each
    opened by descriptor without following a link and checked against the noted identity, so a link or another folder put in their
    place is left alone, and so is whatever it points at. Returns the bytes freed."""
    freed = 0
    with _PRUNE_LOCK:
        try:
            base = guest_dir(guest_root(prefix), prefix)
        except OSError:
            return 0
        try:
            for k in range(1, generation):
                for rel in ('Users/runner.g%d' % k, 'Users/runner.g%d.reset' % k) if k <= generation - keep else ():
                    got = _open_archive(base, prefix, rel)
                    if got is None:
                        continue
                    parent, name, fd = got
                    try:
                        ident = os.fstat(fd)
                        freed += _rm_contents(fd, ident.st_dev)
                        cur = os.stat(name, dir_fd=parent, follow_symlinks=False)
                        if (cur.st_dev, cur.st_ino) == (ident.st_dev, ident.st_ino):
                            os.rmdir(name, dir_fd=parent)
                    except OSError:
                        pass
                    finally:
                        os.close(fd)
                        os.close(parent)
                got = _open_archive(base, prefix, 'frames.g%d' % k)
                if got is not None:
                    parent, name, fd = got
                    try:
                        freed += _rm_contents(fd, os.fstat(fd).st_dev, keep=KEPT_OF_A_START)
                    except OSError:
                        pass
                    finally:
                        os.close(fd)
                        os.close(parent)
        finally:
            os.close(base)
    return freed


START_ROOM = 256 << 20   # a start writes its pictures and logs (54 MB were seen), and with --clear-state a home of up to 72 MB


def room_for_a_start(prefix, generation, record):
    """on a device whose disk is nearly full the generations older than GENERATION go before the next start: without room no app
    comes up, and only `down` helped"""
    with contextlib.suppress(OSError):
        st = os.statvfs(prefix)
        free = st.f_bavail * st.f_frsize
        if free < START_ROOM:
            freed = prune_old_generations(prefix, generation)
            record['launch']['room_cleared'] = {'generation': generation, 'free_bytes': free, 'freed_bytes': freed}


def prune_once_it_stands(prefix, generation, within=30.0):
    """prune_old_generations on a thread of its own, after a relaunch: once the new app's first screen is there (or WITHIN seconds are
    over: an app without the observer never says so), and behind everything else that wants a processor"""
    with contextlib.suppress(OSError):
        os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 19)   # this thread's alone
    until = time.monotonic() + within
    while time.monotonic() < until and guest_lstat(guest_root(prefix), Path(prefix) / 'frames/frostline-ui-ready') is None:
        time.sleep(0.5)
    prune_old_generations(prefix, generation)


def copy_state_from(prefix, run, state_from, users, generation):
    """lab bisect of first-generation state: the app home of the next generation is a copy of a prepared tree under RUN. The source is
    chosen and copied under the prune lock, after the home being left is archived: a prune pass cannot delete it mid-copy."""
    with _PRUNE_LOCK:
        src = Path(state_from).resolve()
        assert src.is_dir() and run.resolve() in src.parents, 'state_from must be a directory under RUN (and not an archived home older than KEEP_GENERATIONS: those are pruned)'
        archive_dir(prefix, users, 'Users/runner.g%d' % generation)
        guest_copytree(run, src, guest_root(prefix), users)


def device_host_stop(device, prefix):
    tree = descendants(device.pid)
    for p in tree:
        try:
            os.kill(p, signal.SIGKILL)
        except OSError:
            pass
    try:
        os.killpg(device.pid, signal.SIGKILL)
    except OSError:
        pass
    try:
        device.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass
    return tree


class KeptServer:
    """canon4.7 --relaunch-keep-server: one darlingserver for every relaunch generation; entering a generation does not
    start one and leaving it does not stop it (the runner stops it once, after the last generation)."""

    def __init__(self, server):
        self.server = server

    def __enter__(self):
        return self.server

    def __exit__(self, *exc):
        return False


def cc_deps(depfile):
    text = Path(depfile).read_text().replace('\\\n', ' ')
    _, _, rest = text.partition(':')
    return sorted(set(t for t in rest.split() if t != '\\'))


def cpu_list_arg(text):
    """canon4.11 P118 (fresh-VM K2): a taskset list ("1,2,3", "4-7") of CPUs this process may use."""
    import re as _re
    if not _re.fullmatch(r'[0-9]+(-[0-9]+)?(,[0-9]+(-[0-9]+)?)*', text or ''):
        raise argparse.ArgumentTypeError('not a CPU list: %r' % text)
    cpus = set()
    for part in text.split(','):
        a, _, b = part.partition('-')
        cpus |= set(range(int(a), int(b or a) + 1))
    # the bound is the online CPUs within this cgroup cpuset; affinity is not a bound (taskset widens it: the lab chain
    # starts the runner under taskset 4,5 and runs the app on 4-7)
    def _set(t):
        out = set()
        for part in t.strip().split(','):
            if part:
                x, _, y = part.partition('-')
                out |= set(range(int(x), int(y or x) + 1))
        return out
    try:
        allowed = _set(open('/sys/devices/system/cpu/online').read())
    except OSError:
        allowed = set(range(os.cpu_count() or 1))
    try:
        cg = open('/proc/self/cgroup').read().strip().split('::')[-1]
        eff = open('/sys/fs/cgroup' + cg + '/cpuset.cpus.effective').read().strip()
        if eff:
            allowed &= _set(eff)
    except (OSError, ValueError):
        pass
    if not cpus or not cpus <= allowed:
        raise argparse.ArgumentTypeError('CPU list %s names CPUs outside the allowed set %s' % (text, ','.join(map(str, sorted(allowed)))))
    return text


def cpu_list_count(text):
    """how many processors a taskset list names"""
    ends = [part.partition('-') for part in text.split(',')]
    return len(set().union(*(range(int(a), int(b or a) + 1) for a, _, b in ends)))


EARLY_SERVICE_CPUS = 4   # with fewer, a service that starts beside an app (runtime/linux-ui-observer/early_calendar.h) takes the app's own time


# canon4.25 goal 6: the launch bounds the runner admits (s): the 10/23/60-minute sessions and the exec-host device's 24 h cap
RUN_BOUNDS = (600, 1380, 3600, 86400)   # the bounds the CLI gave up to canon4.37.4 (--minutes 10, 23, 60; 86400 = exec host)


CGROUP_FILES = ('memory.events', 'memory.peak', 'memory.max', 'pids.events', 'pids.peak', 'pids.max')


def unit_cgroup():
    """CENSUS-fixed-limits rows 9 and 12: the unit's own memory and task accounting, read at runner finalization
    while its cgroup still exists (installed launches also attach ExecStopPost in canon/stack/runner/launch.py so
    counters survive the runner being SIGKILLed). Returns {'unit': <unit name without uid>, 'files': {name: text}}
    for this launch's unit only (anchoring to the outermost enclosing ios-linux-app-*.service ancestor so a child
    cgroup or nested lookalike cannot shadow its parent unit, resolving through covering cgroup2 mounts in
    /proc/self/mountinfo, and omitting the raw user-slice path). None when nothing could be read."""
    try:
        with open('/proc/self/cgroup') as stream:
            lines = [x for x in stream.read().splitlines() if x.startswith('0::')]   # the unified (v2) line only
    except (OSError, ValueError):   # a UnicodeDecodeError is a ValueError
        return None
    if not lines:
        return None
    rel = lines[-1][3:].strip()
    parts = [p for p in rel.split('/') if p]
    if not parts or any(p in ('.', '..') for p in parts):
        return None
    unit_rel = unit_name = None
    for idx, part in enumerate(parts):
        if part.startswith('ios-linux-app-') and part.endswith('.service'):
            unit_rel = '/' + '/'.join(parts[:idx + 1])
            if '@' in part:
                head, tail = part[:-len('.service')].split('@', 1)
                unit_name = (head + '.service') if tail.isdigit() else part
            else:
                unit_name = part
            break
    if not unit_rel:
        return None

    def _unescape(text):
        out, i, n = [], 0, len(text)
        while i < n:
            if text[i] == '\\' and i + 3 < n and all(c in '01234567' for c in text[i + 1:i + 4]):
                out.append(chr(int(text[i + 1:i + 4], 8)))
                i += 4
            else:
                out.append(text[i])
                i += 1
        return ''.join(out)

    def _safe_abs(path):
        segs = [s for s in path.split('/') if s]
        return path.startswith('/') and not any(s in ('.', '..') for s in segs)

    mounts = []
    try:
        with open('/proc/self/mountinfo') as stream:
            for line in stream.read().splitlines():
                before, sep, after = line.partition(' - ')
                if not sep:
                    continue
                aft = after.split()
                if not aft or aft[0] != 'cgroup2':
                    continue
                bef = before.split()
                if len(bef) < 5:
                    continue
                mroot = _unescape(bef[3])
                mpoint = _unescape(bef[4])
                if _safe_abs(mroot) and _safe_abs(mpoint):
                    pair = (mroot.rstrip('/') or '/', mpoint.rstrip('/') or '/')
                    if pair not in mounts:
                        mounts.append(pair)
    except (OSError, ValueError):
        pass
    if not mounts:
        mounts = [('/', '/sys/fs/cgroup')]

    seen = []
    for mroot, mpoint in mounts:
        if mroot == '/':
            sub = unit_rel
        elif unit_rel == mroot:
            sub = ''
        elif unit_rel.startswith(mroot + '/'):
            sub = unit_rel[len(mroot):]
        else:
            continue
        base = (mpoint.rstrip('/') + sub) or '/'
        if base in seen:
            continue
        seen.append(base)
        files = {}
        for name in CGROUP_FILES:
            try:
                with open(base + '/' + name) as stream:
                    files[name] = stream.read(4096)
            except (OSError, ValueError):
                pass
        if files:
            return {'unit': unit_name, 'files': files}
    return None


def record_unit_cgroup(record):
    """put the unit's cgroup accounting into the run record; never raises: teardown must reach save() whatever the
    cgroup files do (a vanished file, a bad byte, a kernel that answers oddly). Stores only a fixed error marker,
    never raw exception text or host paths."""
    try:
        cgroup = unit_cgroup()
        if cgroup:
            record['cgroup'] = cgroup
    except Exception:
        record['cgroup_error'] = 'cgroup-read-failed'


def run_bound_ok(seconds):
    """canon4.37.5: a product launch may be bound to any whole number of seconds from 1 minute to 24 hours (frostline up
    --minutes N, #686). It was RUN_BOUNDS only, so `up --minutes 5` passed the CLI and the launcher and died here with
    '--late-ui-observer requires --ui-observer and --seconds 600' (MEASURED on the installed 4.37.5 r1). Nothing below depends on
    the bound's value: the late observer and hosted-frame samples are offsets from the launch, not from its end."""
    return 60 <= seconds <= 86400


# lab 2 C90: UIInterfaceOrientation values; SpringBoard's launch preference with the device held portrait (MEASURED on the Mac
# simulator for a LandscapeLeft+LandscapeRight app: LandscapeRight, the home indicator on the right)
_ORIENTATIONS = {'UIInterfaceOrientationPortrait': 1, 'UIInterfaceOrientationPortraitUpsideDown': 2,
                 'UIInterfaceOrientationLandscapeLeft': 4, 'UIInterfaceOrientationLandscapeRight': 3}  # C98: UIKit's values (Right=3)
_LAUNCH_PREFERENCE = (1, 3, 4, 2)  # C98: Portrait, LandscapeRight (3), LandscapeLeft (4)


def launch_orientation(app, override='', idiom='phone'):
    """The interface orientation the scene is granted at launch, from the app's Info.plist (the device's own key first)."""
    if override == 'portrait':
        return {'orientation': 1, 'source': 'FROSTLINE_LAUNCH_ORIENTATION=portrait'}
    try:
        info = plistlib.loads((Path(app) / 'Info.plist').read_bytes())
    except Exception:
        return {'orientation': 1, 'source': 'no readable Info.plist'}
    own = 'UISupportedInterfaceOrientations~' + {'pad': 'ipad'}.get(idiom, 'iphone')
    key = next((k for k in (own, 'UISupportedInterfaceOrientations') if isinstance(info.get(k), list)), None)
    listed = [_ORIENTATIONS[o] for o in (info.get(key) or []) if o in _ORIENTATIONS]
    if not listed:
        return {'orientation': 1, 'source': (key or 'UISupportedInterfaceOrientations') + ' empty or absent'}
    initial = _ORIENTATIONS.get(info.get('UIInterfaceOrientation'))
    pick = 1 if 1 in listed else (initial if initial in listed else next(o for o in _LAUNCH_PREFERENCE if o in listed))
    return {'orientation': pick, 'source': key, 'supported': listed}


def listed_orientations(launch):
    """what the app's Info.plist lists (LAUNCH, of launch_orientation) as host_scene.m reads it: bits 1 to 4, all but upside down for no list"""
    return hex(sum(1 << o for o in set(launch.get('supported') or [1, 3, 4])))


# lab 2 C106: system app-group containers every device has (the Files app's "On My iPhone" root is the LocalStorage file
# provider's group container: FileProvider.framework asks containermanagerd for it with container_query_*).
SYSTEM_GROUP_CONTAINERS = {'group.com.apple.FileProvider.LocalStorage': ['File Provider Storage']}


GROUP_CONTAINERS_MAX = 256   # app-group containers published per launch (an app declares a few; 2,000 took 6.8 s, MEASURED)


def publish_group_containers(users):
    """lab 2 C106: Frostline keeps app-group containers in the app's home (P78: $HOME/Library/Group Containers/<id>, which
    app_groups.m answers inside the app). Hosted daemons ask containermanagerd instead (container_query_*), whose AppGroup
    class directory is $HOME/Containers/Shared/AppGroup (the same device home) and was empty, so fileproviderd found no
    LocalStorage container ("Error fetching group container", no "On My iPhone"). Each group container of the home, and the
    system ones (SYSTEM_GROUP_CONTAINERS), gets the container metadata a fresh one carries and an entry <uuid> in the class
    directory (a relative symlink to it; the uuid is stable per identifier). FROSTLINE_GROUP_CONTAINERS_MCM=0 = off.
    Every name is made, moved and removed by folder fd below the guest write root (guest_*), no folder on the way a link: a link the
    app left where a folder is expected, or a system group's entry linked anywhere but its class folder, is never followed; that group
    (or, for the two parent folders, all of them) is left as it is and named in 'refused'."""
    out = {'published': [], 'created': [], 'moved': [], 'refused': []}
    users = Path(os.path.abspath(users))
    anchor = guest_root(users.parents[1])
    groups = users / 'Library/Group Containers'
    cls = users / 'Containers/Shared/AppGroup'

    def kind(p):   # the file type of P, read without following a link; None when it (or a folder above it) is missing or a link
        st = guest_lstat(anchor, p)
        return st and stat.S_IFMT(st.st_mode)

    def refuse(p, error):
        out['refused'].append({'path': str(p.relative_to(users)), 'why': '%s: %s' % (errno.errorcode.get(error.errno, error.errno), error.strerror)})

    def meta(folder, gid, uid):   # a link, FIFO or folder at the name: refused, never written through
        if kind(folder / '.com.apple.mobile_container_manager.metadata.plist') not in (None, stat.S_IFREG):
            raise OSError(errno.EINVAL, 'its container metadata is not a regular file')
        if not kind(folder / '.com.apple.mobile_container_manager.metadata.plist'):
            guest_write(anchor, folder / '.com.apple.mobile_container_manager.metadata.plist', plistlib.dumps({'MCMMetadataIdentifier': gid,
                'MCMMetadataContentClass': 7, 'MCMMetadataSchemaVersion': 1, 'MCMMetadataUUID': uid, 'MCMMetadataInfo': {}}, fmt=plistlib.FMT_BINARY))
    for folder in (cls, groups):
        try:
            guest_mkdir(anchor, folder, parents=True, exist_ok=True)
        except OSError as error:
            refuse(folder, error)
            return out
    # lab 2 C114: a system group container is the real directory in the class directory, as on a Mac, and its
    # Library/Group Containers/<id> entry is the relative symlink. The File Provider names its items by the paths it opens
    # (realpath): with the symlink the other way round they were under Library/Group Containers, outside the domain's storage
    # URL (Containers/Shared/AppGroup/<uuid>/File Provider Storage), so the picker found "No valid file provider found from
    # URL" for a picked file (MEASURED t51 i13). push-file --to files and the app-data save follow the symlink unchanged.
    for gid, subs in SYSTEM_GROUP_CONTAINERS.items():
        uid = str(uuid.uuid5(uuid.NAMESPACE_URL, 'frostline-group:' + gid)).upper()
        real, entry, link = cls / uid, groups / gid, '../../Containers/Shared/AppGroup/' + uid
        try:
            if kind(real) == stat.S_IFLNK:
                guest_unlink(anchor, real)
            if kind(entry) == stat.S_IFDIR:
                if kind(real) == stat.S_IFDIR:
                    d = guest_dir(anchor, entry)
                    try:
                        names = os.listdir(d)
                    finally:
                        os.close(d)
                    for name in names:
                        if not kind(real / name):
                            guest_rename(anchor, entry / name, real / name)
                    with contextlib.suppress(OSError):
                        guest_rmtree(anchor, entry)
                else:
                    guest_rename(anchor, entry, real)   # a file or other name at REAL: EEXIST/ENOTDIR, refused
                out['moved'].append(gid)
            elif kind(entry) == stat.S_IFLNK and guest_readlink(anchor, entry) != link:
                raise OSError(errno.ELOOP, 'a link to %s, not its class folder' % guest_readlink(anchor, entry))
            guest_mkdir(anchor, real, exist_ok=True)
            if kind(entry) != stat.S_IFLNK:
                guest_symlink(anchor, link, entry)
            meta(real, gid, uid)
            out['published'].append({'id': gid, 'uuid': uid, 'real': 'class directory'})
            for sub in subs:
                if kind(real / sub) != stat.S_IFDIR:
                    guest_mkdir(anchor, real / sub, exist_ok=True)
                    out['created'].append(gid)
        except OSError as error:
            refuse(entry, error)
    d = guest_dir(anchor, groups)
    try:
        names = sorted(os.listdir(d))
    finally:
        os.close(d)
    published = 0
    for i, name in enumerate(names):
        if published == GROUP_CONTAINERS_MAX:   # the rest left as they are, named (bounded) in one refusal
            rest = [n for n in names[i:] if n not in SYSTEM_GROUP_CONTAINERS]
            out['refused'].append({'path': 'Library/Group Containers', 'why': 'more than %d group containers' % GROUP_CONTAINERS_MAX,
                                   'names': rest[:64], 'count': len(rest)})
            break
        g = groups / name
        if kind(g) == stat.S_IFLNK and name not in SYSTEM_GROUP_CONTAINERS:
            refuse(g, OSError(errno.ELOOP, 'a link, not a folder'))
        if kind(g) != stat.S_IFDIR or not re.fullmatch(r'[A-Za-z0-9._-]{1,200}', name):
            continue
        uid = str(uuid.uuid5(uuid.NAMESPACE_URL, 'frostline-group:' + name)).upper()
        try:
            meta(g, name, uid)
            if not kind(cls / uid):
                guest_symlink(anchor, '../../../Library/Group Containers/' + name, cls / uid)
        except OSError as error:
            refuse(g, error)
            continue
        out['published'].append({'id': name, 'uuid': uid})
        published += 1
    return out


def home_rel(anchor, home, rel):
    """REL below HOME with each link in it read by descriptor (below ANCHOR, the guest write root) and followed only while it stays
    in HOME, lexically; None when one leads out of HOME or there are more than 40"""
    todo, out, hops = list(rel.parts), [], 0
    while todo:
        part = todo.pop(0)
        if part == '..':
            if not out:
                return None
            out.pop()
            continue
        target = guest_readlink(anchor, home.joinpath(*out, part))
        if target is None:
            out.append(part)
            continue
        hops += 1
        target = Path(target)
        if hops > 40 or (target.is_absolute() and not target.is_relative_to(home)):
            return None
        if target.is_absolute():
            out, target = [], target.relative_to(home)
        todo = list(target.parts) + todo
    return Path(*out)


def is_link_at(name, fd):
    try:
        return bool(os.readlink(name, dir_fd=fd))
    except OSError:
        return False


class HomeFolders:
    """The folders of HOME from its top to the one used last, open by descriptor, for a caller that goes through a tree in order.
    A folder is made and opened O_NOFOLLOW from the open one above it; a link on the way is followed by home_rel, so only inside
    HOME. Resolving and opening each saved name from the top again cost 66 opens a file (MEASURED: 826 files 4.0 s of an 11 s
    start on 4 processors, 0.6 s this way)."""

    def __init__(self, anchor, home):
        self.anchor, self.home, self.parts = anchor, home, []
        self.open = [(Path(), guest_dir(anchor, home, create=True))]   # [(the folder's own path below HOME, its fd)]

    def close(self, keep=0):
        while len(self.open) > keep:
            os.close(self.open.pop()[1])

    def enter(self, rel):
        """(path below HOME with no link in it, fd) of the folder REL, or None when a link leads out of HOME on the way"""
        same = next((i for i, (a, b) in enumerate(zip(self.parts, rel.parts, strict=False)) if a != b), min(len(self.parts), len(rel.parts)))
        self.close(same + 1)
        del self.parts[same:]
        for name in rel.parts[same:]:
            where, fd = self.open[-1]
            if is_link_at(name, fd):
                where = home_rel(self.anchor, self.home, where / name)
                if where is None:
                    return None
                new = guest_dir(self.anchor, self.home / where, create=True)
            else:
                where = where / name
                with contextlib.suppress(FileExistsError):
                    os.mkdir(name, dir_fd=fd)
                new = os.open(name, _GDIR, dir_fd=fd)
            self.open.append((where, new))
            self.parts.append(name)
        return self.open[-1]


# The runtime's drawn icons. The icon service (iconservicesagent) keeps every icon it drew in ICON_FOLDER, found again by bundle id, size,
# scale and look, and goes on from that folder at its next start (job_identity.c gives it the two answers it asks for first). So the pictures
# a phone drew while only the runtime's own app (Settings) ran in it are kept once for the runtime and handed to every phone that starts such
# an app: Settings has its icons in the first picture, where it showed grey squares for about ten seconds (MEASURED iOS 26.5).
# - The folder of an app's own saved home never comes back (app_data_restore): the service does not notice a new build of an app, and with the
#   folder kept it showed the old build's icon for good (MEASURED: red, then a blue build: red in 4 of 4 pictures; without it blue at once).
# - A set holds only what a phone drew that ran no other app and no tool of a person's, and only such phones get it: no app's picture
#   reaches another phone.
# - The service starts again within a phone too, after a minute without a question: it keeps the folder over that only while ICON_OWN_APPS is
#   there. It goes before another app comes (icons_other_app), and a phone that starts with a person's app never has it.
# - One set per runtime, drawing layer (a mended layer draws anew), scale, look and language (the service throws away a folder of another
#   one). A phone starts from the set and hands back that and what it drew itself; of two phones at once the one with more pictures stays.
# - A set is read back whole and by its digests, under a lock: one that a power cut left half written is thrown away and drawn again.
ICON_GROUP = Path('Containers/Shared/SystemGroup/systemgroup.com.apple.lsd.iconscache')
ICON_FOLDER = ICON_GROUP / 'Library/Caches/com.apple.IconsCache'
# The folder's manager (containermanagerd) notes in the home which build ran last. On iOS 27 a home without that note is an updated one to it, and
# it throws the kept pictures away: on a new phone Settings had no icon for 5 s, from its second start on all at once (MEASURED 27.2: with the
# build alone in the note all 9 in the first picture, without the note or with another of its lines 0). iOS 26.5 keeps them without it.
CONTAINER_NOTE, CONTAINER_NOTE_SINCE = Path('Library/MobileContainerManager/System/mcm_migration_status.plist'), 27
ICON_OWN_APPS = '.frostline-own-apps'   # at the phone's root (job_identity.c FL_OWN_APPS)
ICON_UUID = '[0-9A-F]{8}(-[0-9A-F]{4}){3}-[0-9A-F]{12}'
ICON_INDEX = {'store.index', 'store-source-registry.map', '__cache_info__'}
ICON_FILE = re.compile(ICON_UUID + r'\.isdata|store\.index|store-source-registry\.map|__cache_info__')
ICON_FILES_MAX, ICON_BYTES_MAX, ICON_NOTE_MAX = 1024, 64 << 20, 64 << 10   # Settings' first screen: 16 files, 2.4 MB (MEASURED)
# the service needs about 7 s from the app's first picture to its own first one, then 2 to 8 s for 13 (MEASURED, 8 processors)
ICON_PAUSE_S, ICON_END_S, ICON_WAIT_S, ICON_LOCK_S = 1.5, 10.0, 60.0, 1.0


def runtime_app(receipt, base_layer):
    """True when the app of RECEIPT is one of the runtime's own (BASE_LAYER): the same files, links and folders, byte for byte, and no other"""
    def same(p, e):
        return sha(p) == e['sha256'] if 'sha256' in e else os.readlink(p) == e['target'] if 'target' in e else p.is_dir()
    try:
        own = Path(base_layer) / 'RuntimeRoot/Applications' / receipt['app_name']
        have = {e['path']: e for e in receipt['entries']}
        return receipt['executable'] in have and have.keys() == {str(p.relative_to(own)) for p in own.rglob('*')} and all(
            same(own / name, e) for name, e in have.items())
    except (OSError, KeyError, TypeError):
        return False


def runtime_version(base_layer):
    return plistlib.loads((Path(base_layer) / 'RuntimeRoot/System/Library/CoreServices/SystemVersion.plist').read_bytes())


def runtime_build(base_layer):
    return runtime_version(base_layer).get('ProductBuildVersion')


def container_note_new(anchor, home, base_layer):
    """a new HOME is told that the runtime of BASE_LAYER ran in it last (CONTAINER_NOTE). One that has a note keeps it: with the note of another
    build it is an updated home indeed, and what iOS does then is right."""
    version = runtime_version(base_layer)
    if int(version['ProductVersion'].split('.')[0]) >= CONTAINER_NOTE_SINCE and not os.path.lexists(Path(home) / CONTAINER_NOTE):
        guest_write(anchor, Path(home) / CONTAINER_NOTE, plistlib.dumps({'LastBuildInfo': version}, fmt=plistlib.FMT_BINARY), mode=0o600, parents=True)


def icon_set(args, record, receipt):
    """{'set': the name of this launch's set, 'of': what it stands for}, or None: no --icon-sets, a test, an app that is not the runtime's
    own, or an icon service without its drawing layer"""
    layer = record.get('daemon_indium_metal')
    if (not getattr(args, 'icon_sets', None) or getattr(args, 'xct', None) or not layer or fl_switch('FROSTLINE_ICON_SET') == '0'
            or not runtime_app(receipt, args.runtime_base_layer)):
        return None
    of = {'schema': 'icon-set/1', 'runtime': args.runtime_base_layer_receipt, 'layer': {k: v for k, v in layer.items() if k not in ('scope', 'env')},
          'scale': args.screen_scale, 'look': args.user_interface_style or 'light', 'language': args.device_language}
    return {'set': hashlib.sha256(json.dumps(of, sort_keys=True).encode()).hexdigest()[:24], 'of': of}


@contextmanager
def icon_sets_lock(root, wait_s=0.0):
    """one phone at a time: a set is read or written in some milliseconds"""
    with open(Path(root) / '.lock', 'a') as f:
        flock_within(f, wait_s)
        yield


def icon_set_doc(cdir):
    """the set's complete.json, or None when there is no whole set"""
    try:
        doc = json.loads((cdir / 'complete.json').read_text())
        return doc if re.fullmatch(ICON_UUID, doc['folder']) and all(ICON_FILE.fullmatch(n) for n in doc['files']) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def icons_start(args, record, receipt, prefix, home):
    """a launch of the app of RECEIPT starts in HOME: with the runtime's drawn icons when it takes part (icon_set). Never fails a launch."""
    try:
        if icons := icon_set(args, record, receipt):
            guest_write(guest_root(prefix), Path(prefix) / ICON_OWN_APPS, '')
            record['icons'] = {**icon_set_place(prefix, home, args.icon_sets, icons, args.runtime_base_layer), 'since': time.monotonic()}
    except Exception as error:   # noqa: BLE001 - a cache only
        record['icons_error'] = repr(error)[:300]


def icons_claim(args, record, receipt, phone):
    """whether the claimed app of RECEIPT and the app of PHONE (its receipt), which this warm phone started for, are one as to the drawn icons:
    both the runtime's own, or neither. Their folder goes in and out with the home only: the folder's manager runs since the phone's start and
    answers nothing for one that comes later, and the icon service ends at such an answer (MEASURED)."""
    placed = bool(record.get('icons'))
    return placed == (placed if receipt == phone else icon_set(args, record, receipt) is not None)


def icons_other_app(record, prefix, receipt=None, base_layer=None):
    """another app takes the place of the one that ran: before the phone knows it, and before anything starts it. Unless its RECEIPT says that
    it is surely the runtime's own (BASE_LAYER), the icon service keeps nothing over its next start, whatever RECORD says, and nothing of this
    phone goes to the set any more. An error when ICON_OWN_APPS is still there: then that app must not start."""
    if receipt and runtime_app(receipt, base_layer):
        return
    own = Path(prefix) / ICON_OWN_APPS
    for remove in (guest_unlink, guest_rmtree):   # the guest may have put a folder there
        with contextlib.suppress(OSError):
            remove(guest_root(prefix), own)
    if record.get('icons'):
        record['icons'].update(other_app=True, done=True)
    if os.path.lexists(own):
        raise RuntimeError('%s could not be removed: the icon service would go on showing old icons' % own)


def icons_begin(record, generation):
    """the phone's first processes run now: icons_look and questions_look count their time from here. A start that has to make the shared cache
    first (the setup's own, on a new account) spends minutes between the seeding of the home and this moment, and both had given up at the first look"""
    if generation == 1 and record.get('icons'):
        record['icons']['since'] = time.monotonic()


def icons_due(record, generation):
    """the runner looks at this phone's icons again (icons_look): it takes part, runs its first app and may still draw"""
    return generation == 1 and bool(record.get('icons')) and not record['icons'].get('done')


def icons_look(args, record, prefix, home):
    """one look at what the phone's icon service has drawn: with a picture newer than the last one kept, all go to the set as soon as the
    service pauses, and the looks end when nothing came for a while. Pauses of seconds lie between its pictures (MEASURED), so one pause is
    not the end. -> True when the record changed. Never fails a launch."""
    icons, last = record['icons'], 0
    with contextlib.suppress(OSError), ExitStack() as fds:
        d, _ = icon_folder(prefix, home)
        fds.callback(os.close, d)
        last = max((os.stat(n, dir_fd=d, follow_symlinks=False).st_mtime for n in os.listdir(d) if n.endswith('.isdata')), default=0)
    age, quiet = time.monotonic() - icons['since'], time.time() - last if last else 0.0
    changed = last > icons['last'] and quiet >= ICON_PAUSE_S
    if changed:
        kept = icon_set_keep(prefix, home, args.icon_sets, icons, args.runtime_base_layer)
        icons.update(kept or {}, last=last if kept else icons['last'])   # None: another phone has the sets just now, so again at the next look
    if age >= ICON_WAIT_S or age >= 20 and quiet >= ICON_END_S:
        icons['done'] = changed = True
    return changed


def icon_folder(prefix, home):
    """(fd, name) of the icon service's one folder of pictures in the device's HOME; OSError when there is none, or more than one"""
    base = Path(home) / ICON_FOLDER
    d = guest_dir(guest_root(prefix), base)
    try:
        found = [n for n in os.listdir(d) if re.fullmatch(ICON_UUID, n)]
    finally:
        os.close(d)
    if len(found) != 1:
        raise OSError(errno.ENOENT, '%d folders of pictures' % len(found), str(ICON_FOLDER))
    return guest_dir(guest_root(prefix), base / found[0]), found[0]


def icon_set_place(prefix, home, root, icons, base_layer):
    """put the set ICONS (icon_set) of the folder ROOT into the device's HOME, before any process of the device can look there.
    -> ICONS and what was done, for the record; icons_look and icon_set_keep take it"""
    t0, out, anchor, cdir = time.monotonic(), {**icons, 'placed': 0, 'last': 0}, guest_root(prefix), Path(root) / icons['set']
    try:
        with icon_sets_lock(cdir.parent, ICON_LOCK_S):
            if not cdir.exists():
                return {**out, 'why': 'no set yet'}
            doc, files = icon_set_doc(cdir), {}
            with contextlib.suppress(OSError):   # missing or not to be read: not whole
                files = {name: (cdir / name).read_bytes() for name in doc['files']} if doc else {}
            if not files or any(hashlib.sha256(files[name]).hexdigest() != digest for name, digest in doc['files'].items()):
                lsd_store_drop(cdir)
                return {**out, 'why': 'the set was not whole: thrown away'}
            os.utime(cdir / 'complete.json')   # used now (frostline_gc.retire_icon_sets)
        for name, data in files.items():
            guest_write(anchor, Path(home) / ICON_FOLDER / doc['folder'] / name, data, mode=0o600, parents=True)
        # without this file the folder's manager (containermanagerd) makes the whole folder anew, empty (MEASURED)
        guest_write(anchor, Path(home) / ICON_GROUP / '.com.apple.mobile_container_manager.metadata.plist', plistlib.dumps({
            'MCMMetadataIdentifier': ICON_GROUP.name, 'MCMMetadataContentClass': 13, 'MCMMetadataSchemaVersion': 1,
            'MCMMetadataUUID': str(uuid.uuid4()).upper(), 'MCMMetadataInfo': {}}, fmt=plistlib.FMT_BINARY))
        container_note_new(anchor, home, base_layer)
        return {**out, 'placed': sum(n.endswith('.isdata') for n in files), 'last': time.time(), 'seconds': round(time.monotonic() - t0, 3)}
    except (OSError, ValueError, KeyError) as error:
        with contextlib.suppress(OSError):
            guest_rmtree(anchor, Path(home) / ICON_GROUP)
        return {**out, 'why': repr(error)[:200]}


def icon_set_keep(prefix, home, root, icons, base_layer):
    """what the device's icon service holds becomes the set ICONS (icon_set_place's record) when it is more than the set, or when the service
    threw away the set it was given. A copy taken while the service draws may miss a picture its index names: the next phone draws that one
    again (MEASURED). Read through the guest helpers: regular files by their names, bounded, before the lock is taken. Never fails a launch.
    -> what to add to ICONS, None when another phone has the sets"""
    of, cdir = icons['of'], Path(root) / icons['set']
    tmp = cdir.parent / ('.%s.%s' % (cdir.name, os.urandom(6).hex()))
    try:
        with ExitStack() as undo:
            undo.callback(shutil.rmtree, tmp, ignore_errors=True)
            d, folder = icon_folder(prefix, home)
            undo.callback(os.close, d)
            names = sorted(n for n in os.listdir(d) if ICON_FILE.fullmatch(n))
            if len(names) > ICON_FILES_MAX:
                return {'kept': 'no: more than %d files' % ICON_FILES_MAX}
            files, left = {}, ICON_BYTES_MAX
            for name in names:
                fd, st = guest_open(d, name, name)
                with open(fd, 'rb') as src:
                    left -= st.st_size
                    if left < 0 or name == '__cache_info__' and st.st_size > ICON_NOTE_MAX:
                        return {'kept': 'no: %s is too large' % name}
                    files[name] = src.read(st.st_size)
            if os.path.lexists(guest_root(prefix) / 'exec'):   # asked after the read: exec_scratch makes it before a person's tool starts here
                return {'kept': "no: a person's tool ran in this phone"}
            drawn = {n for n in files if n.endswith('.isdata')}
            if not ICON_INDEX.issubset(files):
                return {'kept': 'no: without ' + ', '.join(sorted(ICON_INDEX.difference(files)))}
            if plistlib.loads(files['__cache_info__']).get('ProductBuildVersion') != runtime_build(base_layer):
                return {'kept': 'no: drawn by another build'}
            undo.enter_context(icon_sets_lock(cdir.parent))
            have = {n for n in (icon_set_doc(cdir) or {'files': {}})['files'] if n.endswith('.isdata')}
            if not drawn or len(drawn) <= len(have) and not (icons.get('placed') and drawn.isdisjoint(have)):
                return {'kept': 'no: nothing new'}
            tmp.mkdir()
            for name, data in files.items():
                (tmp / name).write_bytes(data)
            (tmp / 'complete.json').write_text(json.dumps({'of': of, 'folder': folder, 'files': {
                name: hashlib.sha256(data).hexdigest() for name, data in files.items()}}))
            lsd_store_drop(cdir)
            os.rename(tmp, cdir)
            icon_sets_retire(cdir.parent, of)
            return {'kept': 'yes'}
    except BlockingIOError:
        return None
    except Exception as error:   # noqa: BLE001 - guest bytes and a cache only
        return {'kept': 'no: ' + repr(error)[:200]}


def icon_sets_retire(root, of):
    """throw away the sets another drawing layer drew for the runtime of the set OF, and what a killed save left (the caller holds the lock)"""
    for cdir in [p for p in Path(root).iterdir() if p.is_dir()]:
        doc = icon_set_doc(cdir) or questions_doc(cdir)
        with contextlib.suppress(KeyError, TypeError):
            if not cdir.name.startswith('.') and doc and (doc['of']['runtime'] != of['runtime'] or doc['of']['layer'] == of['layer']):
                continue
        lsd_store_drop(cdir)


# The icons of the system's questions. Apple's permission service (tccd) shows a question only once the icon above it lies in its own tmp
# folder (QUESTION_FOLDER: the microphone with the blue hand), and the icon service draws it with Apple's shaders, translated and compiled
# anew on every phone: the question stood 4.2 to 5.9 s after the app had asked, with the file already there after 0.06 to 0.1 s, on a Mac
# after 0.2 to 0.3 s (MEASURED iOS 26.5). So Apple's own Settings has them all drawn once (question_icons.m), on a quiet phone where no other app
# runs, and each phone starts with those that its app can ask for.
# - What is kept comes from a phone that ran the runtime's own app and no tool of a person's (icons_due, icon_set_keep), never from an app's phone.
# - One set per runtime and drawing layer, beside the sets of the drawn icons and under their lock. A file is named by its question and scale.
# - The service puts the hand on the other side for a language written from right to left: such a phone draws its own, as before.
QUESTION_FOLDER = Path('tmp/com.apple.tccd')
QUESTION_FILE = re.compile(r'(kTCCService[A-Za-z]{1,64})@[1-3]x\.png')
QUESTION_DRAWN = re.compile(r'(?:kTCCService)?([A-Za-z]{1,64}@[1-3]x\.png)')   # for Settings the service leaves the first word out of the name
QUESTION_DONE = Path('tmp/frostline-question-icons')   # question_icons.m writes it when every icon was asked for
QUESTION_FILES_MAX, QUESTION_BYTES_MAX, QUESTION_WAIT_S = 128, 16 << 20, 150.0   # 26.5: 25 files
QUESTION_RIGHT_TO_LEFT = {'ar', 'ckb', 'dv', 'fa', 'he', 'ps', 'sd', 'ug', 'ur', 'yi'}
QUESTION_USES = {   # the text an app must declare before it may ask -> the questions
    'NSBluetoothAlwaysUsageDescription': ('BluetoothAlways',), 'NSCalendarsFullAccessUsageDescription': ('Calendar',),
    'NSCalendarsUsageDescription': ('Calendar',), 'NSCalendarsWriteOnlyAccessUsageDescription': ('Calendar',),
    'NSCameraUsageDescription': ('Camera',), 'NSContactsUsageDescription': ('AddressBook',), 'NSFaceIDUsageDescription': ('FaceID',),
    'NSFocusStatusUsageDescription': ('FocusStatus',), 'NSHomeKitUsageDescription': ('Willow',), 'NSMicrophoneUsageDescription': ('Microphone',),
    'NSMotionUsageDescription': ('Motion',), 'NSPhotoLibraryAddUsageDescription': ('PhotosAdd',), 'NSPhotoLibraryUsageDescription': ('Photos', 'PhotosAdd'),
    'NSRemindersFullAccessUsageDescription': ('Reminders',), 'NSRemindersUsageDescription': ('Reminders',),
    'NSSpeechRecognitionUsageDescription': ('SpeechRecognition',)}


def questions_set(args, record):
    """{'set': name, 'of': what it stands for} of the icons of the questions, or None: no --icon-sets, no genuine permission service, no drawing
    layer, or a language that has them the other way round"""
    layer = record.get('daemon_indium_metal')
    if (not getattr(args, 'icon_sets', None) or 'com.apple.tccd' not in (args.launchd_job or []) or not layer or fl_switch('FROSTLINE_QUESTION_ICONS') == '0'
            or re.split('[-_]', args.device_language or 'en')[0] in QUESTION_RIGHT_TO_LEFT):
        return None
    of = {'schema': 'question-icons/1', 'runtime': args.runtime_base_layer_receipt, 'layer': {k: v for k, v in layer.items() if k not in ('scope', 'env')}}
    return {'set': 'questions-' + hashlib.sha256(json.dumps(of, sort_keys=True).encode()).hexdigest()[:24], 'of': of}


def questions_doc(cdir):
    """the set's complete.json, or None when there is no whole set"""
    try:
        doc = json.loads((cdir / 'complete.json').read_text())
        return doc if doc['of']['schema'] == 'question-icons/1' and doc['files'] and all(QUESTION_FILE.fullmatch(n) for n in doc['files']) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def questions_app(record, app):
    """the app that asks: under a UI test the app under test, not the runner APP"""
    target = (record.get('uitest_target_job') or {}).get('program')
    return Path(target).parent if target else Path(app)


def questions_start(args, record, prefix, home, app):
    """a launch of APP starts in HOME: the icons of the questions it declares lie there before it can ask. Never fails a launch."""
    try:
        if not (icons := questions_set(args, record)):
            return
        if getattr(args, 'draw_question_icons', False):   # questions_look: `setup` and the worker after a `down` wait for its word
            record['question_icons'] = {**icons, 'drawing': True}
            return
        info = plistlib.loads((questions_app(record, app) / 'Info.plist').read_bytes())
        ask = sorted({'kTCCService' + q for key, qs in QUESTION_USES.items() if isinstance(info.get(key), str) and info[key].strip() for q in qs})
        t0, cdir, out = time.monotonic(), Path(args.icon_sets) / icons['set'], {**icons, 'ask': ask, 'placed': 0}
        record['question_icons'] = out
        if not ask:
            return
        with icon_sets_lock(cdir.parent, ICON_LOCK_S):
            if not (doc := questions_doc(cdir)):
                out['why'] = 'no set yet'
                return
            files = {n: (cdir / n).read_bytes() for n in doc['files'] if QUESTION_FILE.fullmatch(n)[1] in ask}
            if any(hashlib.sha256(data).hexdigest() != doc['files'][n] for n, data in files.items()):
                lsd_store_drop(cdir)
                out['why'] = 'the set was not whole: thrown away'
                return
            os.utime(cdir / 'complete.json')   # used now (frostline_gc.retire_icon_sets)
        for name, data in files.items():
            guest_write(guest_root(prefix), Path(home) / QUESTION_FOLDER / name, data, mode=0o600, parents=True)
        out.update(placed=len(files), seconds=round(time.monotonic() - t0, 3))
    except Exception as error:   # noqa: BLE001 - a cache only
        record['question_icons'] = {'error': repr(error)[:300]}


def questions_due(args, record, generation):
    """this phone draws the icons of the questions (--draw-question-icons): the runtime's own app alone runs in it (icon_set) and is not through"""
    icons = record.get('icons')
    return bool(getattr(args, 'draw_question_icons', False)) and generation == 1 and bool(icons) and not icons.get('other_app') and 'drawn' not in (
        record.get('question_icons') or {})


def questions_look(args, record, prefix, home):
    """one look: when Settings has asked for every icon (QUESTION_DONE), what the service drew becomes the set. -> True when the record changed"""
    icons, anchor = questions_set(args, record), guest_root(prefix)
    if not icons:
        record['question_icons'] = {'drawn': 'no: this phone has no such service'}
        return True
    if questions_doc(Path(args.icon_sets) / icons['set']):
        record['question_icons'] = {**icons, 'drawn': 'no: they are kept already'}
        return True
    if guest_lstat(anchor, Path(home) / QUESTION_DONE) is None:
        if time.monotonic() - record['icons']['since'] < QUESTION_WAIT_S:
            return False
        record['question_icons'] = {**icons, 'drawn': 'no: Settings did not say that it was through'}
        return True
    record['question_icons'] = {**icons, 'drawn': questions_keep(args, icons, anchor, Path(home) / QUESTION_FOLDER)}
    return True


def questions_keep(args, icons, anchor, folder):
    """the pictures in the service's FOLDER become the set ICONS: regular files by their names, bounded, read before the lock. -> what was done"""
    cdir = Path(args.icon_sets) / icons['set']
    tmp = cdir.parent / ('.%s.%s' % (cdir.name, os.urandom(6).hex()))
    try:
        with ExitStack() as undo:
            undo.callback(shutil.rmtree, tmp, ignore_errors=True)
            d = guest_dir(anchor, folder)
            undo.callback(os.close, d)
            names = sorted(n for n in os.listdir(d) if QUESTION_DRAWN.fullmatch(n))
            if not names or len(names) > QUESTION_FILES_MAX:
                return 'no: %d pictures' % len(names)
            files, left = {}, QUESTION_BYTES_MAX
            for name in names:
                fd, st = guest_open(d, name, name)
                with open(fd, 'rb') as src:
                    left -= st.st_size
                    if left < 0:
                        return 'no: %s is too large' % name
                    data = files['kTCCService' + QUESTION_DRAWN.fullmatch(name)[1]] = src.read(st.st_size)
                if not data.startswith(b'\x89PNG\r\n\x1a\n'):
                    return 'no: %s is no picture' % name
            if os.path.lexists(anchor / 'exec'):   # asked after the read, as icon_set_keep
                return "no: a person's tool ran in this phone"
            undo.enter_context(icon_sets_lock(cdir.parent, ICON_LOCK_S))
            tmp.mkdir()
            for name, data in files.items():
                (tmp / name).write_bytes(data)
            (tmp / 'complete.json').write_text(json.dumps({'of': icons['of'], 'files': {n: hashlib.sha256(data).hexdigest() for n, data in files.items()}}))
            lsd_store_drop(cdir)
            os.rename(tmp, cdir)
            icon_sets_retire(cdir.parent, icons['of'])
            return len(files)
    except Exception as error:   # noqa: BLE001 - guest bytes and a cache only
        return 'no: ' + repr(error)[:200]


# A scene of an app had the display host's process number in its name until 0.5.1, so each start left the folder of its scene's state behind
# and none found the last one's again (kept_scene.h has the lasting name).
OLD_SCENE = re.compile(r'org\.ios-linux-lab\.host\.[0-9]+\.[0-9]+\.legacy(\.[0-9]+)?')


def old_scene(rel):
    """REL, a path in a saved home, is a scene's state that no start reads again, or lies in one: a folder with a name that only this runner
    gave, right in an app's savedState. What the app or UIKit put there under any other name is not."""
    p = rel.parts
    return any(OLD_SCENE.fullmatch(p[i]) and p[i - 1].endswith('.savedState') and p[i - 2] == 'Saved Application State' for i in range(2, len(p)))


SCENE_FORGET = 'forget-scene'   # in frames/: the next start of the app gets nothing back of its scene (listener.m takes it away)


def app_data_restore(users, store, seeded, prefix, *, staged=False, held=()):
    """canon4.25 goal 1 (root's rule: app data persists as on the simulator): copy the saved home (<store>/home) over the
    launch-seeded application home. Files the launch seeds (device preferences, trust store) keep the seed's bytes; tmp/ starts
    empty, as CoreSimulator clears it, and the icon service's folder stays away (ICON_GROUP).
    Refused (and the save at the end refused too, so nothing is lost) when the saved tree does
    not fit the prefix with 64 MiB to spare. Writes PREFIX/.frostline-appdata.json, which run.sh's save reads. What a home saved
    before still has of the caches in the folders HELD (hold_caches: already there, on disk) is left out, trustd's `private` is not. So
    are the scenes' old folders (old_scene): the next save then keeps a home without them."""
    t0 = time.monotonic()
    home = store / 'home'
    if not home.is_dir() and (store / 'home.old').is_dir():
        home = store / 'home.old'   # canon4.36: a save crashed between its renames (appdata.py restores it on the next save)
    out = {'store': str(store), 'restore': 'none saved', 'files': 0, 'bytes': 0, 'seed_kept': 0}
    if home.is_dir():
        entries, need = [], 0
        for p in sorted(home.rglob('*')):
            rel = p.relative_to(home)
            if rel.parts[0] == 'tmp' or rel.parts[0].startswith('.frostline') or rel.is_relative_to(ICON_GROUP):
                continue
            if any(rel != h and rel.is_relative_to(h) and not rel.is_relative_to(h / 'private') for h in held):
                continue
            if old_scene(rel):
                out['old_scenes'] = out.get('old_scenes', 0) + (OLD_SCENE.fullmatch(rel.name) is not None)
                continue
            if p.is_symlink() or p.is_dir() or p.is_file():
                entries.append((p, rel))
                if p.is_file() and not p.is_symlink():
                    need += p.stat().st_size
        st = os.statvfs(prefix)
        free = st.f_bavail * st.f_frsize
        if need + (64 << 20) > free:
            out.update(restore='skipped', why='the saved data (%d MiB) does not fit the launch prefix (%d MiB free)' % (need >> 20, free >> 20))
        else:
            anchor, users = guest_root(prefix), Path(os.path.abspath(users))
            folders = None

            def put(p, d, name):
                with open(p, 'rb') as fi:
                    st = os.fstat(fi.fileno())
                    tmp, fd = _guest_temp(d, name, mode=0o600)
                    try:
                        with open(fd, 'wb') as fo:
                            shutil.copyfileobj(fi, fo)
                            fo.flush()   # before the times: bytes written after them made every restored file new
                            os.fchmod(fo.fileno(), stat.S_IMODE(st.st_mode) & 0o777)
                            _guest_copy_meta(fi.fileno(), fo.fileno(), st)
                        os.replace(tmp, name, src_dir_fd=d, dst_dir_fd=d)
                    except BaseException:
                        with contextlib.suppress(OSError):
                            os.unlink(tmp, dir_fd=d)
                        raise
                out['files'] += 1
                out['bytes'] += st.st_size

            try:   # a folder at a saved file's name or a file at a saved folder's (the app's own) is a skipped restore, not a failed launch
                folders = HomeFolders(anchor, users)
                for p, rel in entries:
                    # SEC-H2: every write goes by descriptor below the guest write root, no component a link; a seed link is followed
                    # only while it stays in the home (home_rel), and a link or FIFO the guest left at a file's name is replaced
                    link = p.is_symlink()
                    if not link and p.is_dir():
                        where = folders.enter(rel)   # made there
                    elif (where := folders.enter(rel.parent)) is not None:
                        here, d = where
                        if link:
                            # a saved link is made again only when its target stays in the home: relative, `..` only at its start (from a
                            # real folder), and resolved as home_rel resolves; the seed's own link at the name (its var link) is kept as it is
                            target = os.readlink(p)
                            parts = Path(target).parts
                            if target == guest_readlink(anchor, users / here / rel.name):
                                continue
                            if (not target or Path(target).is_absolute() or '..' in parts[next((i for i, x in enumerate(parts) if x != '..'), len(parts)):]
                                    or home_rel(anchor, users, here / target) is None):
                                where = None
                            else:
                                with contextlib.suppress(FileExistsError):
                                    os.symlink(target, rel.name, dir_fd=d)
                        elif is_link_at(rel.name, d):
                            where = home_rel(anchor, users, here / rel.name)
                            if where is not None and str(where) in seeded:
                                out['seed_kept'] += 1
                            elif where is not None:
                                with guest_parent(anchor, users / where, create=True) as (d, name):
                                    put(p, d, name)
                        elif str(here / rel.name) in seeded:
                            out['seed_kept'] += 1
                        else:
                            put(p, d, rel.name)
                    if where is None:   # a link on the way, or a saved link's target, leads out of the home (the device's var link: lsd's folder): refused, reported
                        out['refused'] = out.get('refused', 0) + 1
                        if out['refused'] <= 20:
                            out.setdefault('refused_paths', []).append(str(rel))
                out['restore'] = 'restored'
                forget_voice_load(anchor, users)
            except OSError as error:
                out.update(restore='skipped', why=repr(error)[:300])
            finally:
                if folders is not None:
                    folders.close()
    out['seconds'] = round(time.monotonic() - t0, 3)
    if not staged:
        guest_write(guest_root(prefix), Path(prefix) / '.frostline-appdata.json', json.dumps(out) + '\n')
    return out


# Each app keeps geod's caches and trustd's valid database beside its saved home, apart from every other app's (they lived in the app's
# home and were cleared with it; a launch without saved data, such as a test, keeps none). Empty, a launch fetched about 100 MB of geod resources and
# valid.apple.com (30 MB) before the first map frame, 15 to 30 s: MapKit had no tile group (+14 s; warm +1.6 s) and a test's first
# capture of a map screen was the placeholder grid (MEASURED lab 7, Toga 00-first, every run; warm: 5 small connections, tiles in 1 s).
# One copy per app on each device, in the app's own saved-data store (STATE/appdata/<device>/<bundle id>/geo-cache/<name>, frostline's
# --geo-cache-dir; a standby claim's from the claimed store), merged both ways: nothing deleted. No app is seeded from another's. A
# launch without saved data (a test, --ephemeral, a standby before its claim) gets an empty throwaway in its control folder instead.
APP_GEO_CACHE = 'geo-cache'   # tools/appdata.py GEO_CACHE
DEVICE_CACHES = {'GeoServices': Path('Library/Caches/GeoServices'), 'geod': Path('Library/Caches/com.apple.geod'),
                 'trustd': Path('private/var/protected/trustd')}
# What of them the phone's daemons use on disk, where the app's store keeps it, not from a copy in the phone's memory (hold_caches): the
# folder below APP_GEO_CACHE, the folder in the home, and the supervisor's name for it (tools/frostline_mount.py HELD_CACHES).
# What a start with cleared app data keeps when its caller set the app's permissions for it (`launchApp` with clearState and permissions): where the
# display host's TCC service, its notification settings and locationd hold their answers. Services and app end with the generation, so they move.
PERMISSION_ANSWERS = {'privacy': Path('Library/TCC'), 'notifications': Path('Library/BulletinBoard'), 'location': Path('Library/Caches/locationd')}
HELD_CACHES = {'trustd': (Path('trustd'), DEVICE_CACHES['trustd'], 'trustd'),
               'GeoServices': (Path('GeoServices/Resources'), DEVICE_CACHES['GeoServices'] / 'Resources', 'maps')}
SET_ASIDE = '.cache-aside-'   # STORE/SET_ASIDE<random>: a kept cache that was not sound and too much to empty before a start (empty_set_aside)
# cv-flake-01 / SEC-geocache: the device caches are small (valid.sqlite3 ~39 MB, geod resources ~100 MB). A single merge never
# reads one file over DEVICE_CACHE_MAX_FILE nor copies more than DEVICE_CACHE_MAX_BYTES in total, so a guest cannot stall the
# runner's 15 s save loop (or fill STATE) with a huge or sparse cache file; anything larger is simply left out of the cache.
DEVICE_CACHE_MAX_FILE = 1 << 30      # 1 GiB per file
DEVICE_CACHE_MAX_BYTES = 4 << 30     # bytes read per merge call (charged on every read, not just installs)
DEVICE_CACHE_MAX_DEPTH = 24          # cache trees are shallow; do not descend past this (bounds cost; avoids fwalk RecursionError)
DEVICE_CACHE_MAX_SECONDS = 5.0       # wall seconds per merge call; whatever is left syncs on the next save
DEVICE_CACHE_QUOTA = 1 << 30         # bytes a device's own cache (STATE side) holds at most, every key together (~150 MB real)
DEVICE_CACHE_ENTRY = 4096            # what one file or directory costs at least: empty entries are not free (inodes, blocks)
DEVICE_CACHE_MAX_FILES = 10_000      # files and folders a held cache is looked through for before a start (a real one has under 200)
PARKED_CACHE_LOOK_S = (15.0, 300.0)  # when a parked runner's worker first looks for a change to save: doubled by every save it woke for


def _stat_at(dir_fd, name):
    try:
        return os.stat(name, dir_fd=dir_fd, follow_symlinks=False) if dir_fd is not None else os.lstat(name)
    except OSError:
        return None


def _same_entry(a, b):
    return a is not None and b is not None and os.path.samestat(a, b)


def _sig(st):   # what a torn copy changes: inode, size, mtime, ctime (the guest cannot set ctime back)
    return st and (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _cost(st):   # what a file takes from the quota: one entry and its blocks; a file not there costs nothing
    return DEVICE_CACHE_ENTRY * (1 - -st.st_size // DEVICE_CACHE_ENTRY) if st else 0


def _cache_use(top, deadline):
    """what the caches in TOP take. A walk the DEADLINE cuts counts as full; so does a folder that cannot be looked into, which a phone
    may have made in a held cache: one closed to this account, or behind more letters than a path may have"""
    use = 0

    def unread(error):
        nonlocal use
        if not isinstance(error, FileNotFoundError):
            use = DEVICE_CACHE_QUOTA + 1
    for d, dirs, files in os.walk(top, onerror=unread):
        if time.monotonic() > deadline:
            return float('inf')
        use += DEVICE_CACHE_ENTRY * len(dirs)
        for f in files:
            use += _cost(_stat_at(None, os.path.join(d, f)))
            if use > DEVICE_CACHE_QUOTA:   # full, however much more there is
                return use
    return use


def _write_all(fd, data):
    off = 0
    while off < len(data):
        off += os.write(fd, data[off:])   # os.write may be short (e.g. a full disk); a partial copy must never be installed


def _copy_fd(src_fd, dir_fd, name, mode, mtime, limit, read_counter):
    """Copy the regular file open on src_fd to a fresh, unpredictable O_EXCL|O_NOFOLLOW temp beside `name` under dir_fd, set its
    mode and mtime on the temp's own descriptor, and return the temp name -- or raise. Reads AT MOST `limit` bytes and raises if the
    source is bigger, so a guest growing the file after the size check (race or ftruncate) cannot make one copy read without bound
    and stall the runner loop. `read_counter[0]` is incremented by every byte read, even on the raising path, so the caller's byte
    budget is charged for a discarded copy too. The temp is O_EXCL + random and mode/mtime are set through the descriptor, so
    nothing is ever reopened by name in a guest dir."""
    tmp = '.%s.new-%s' % (name, secrets.token_hex(8))
    tfd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=dir_fd)
    copied = 0
    try:
        os.lseek(src_fd, 0, os.SEEK_SET)
        while chunk := os.read(src_fd, min(1 << 20, limit - copied + 1)):
            copied += len(chunk)
            read_counter[0] += len(chunk)
            if copied > limit:
                raise OSError('source grew past the size cap during the copy')
            _write_all(tfd, chunk)
        os.fchmod(tfd, mode)
        os.utime(tfd, (mtime, mtime))   # equal to the source's time: the copy is not copied back
    except BaseException:
        os.close(tfd)
        with contextlib.suppress(OSError):
            os.unlink(tmp, dir_fd=dir_fd)
        raise
    os.close(tfd)
    return tmp


def device_cache_merge(src_fd, dst_fd, state, styles_since=0):
    """Copy into the dst directory (fd) what it lacks or holds older, reading the src tree WITHOUT EVER FOLLOWING A SYMLINK:
    directories come from os.fwalk (follow_symlinks=False, so a symlinked subfolder is never entered), every source file is opened
    O_NOFOLLOW relative to the walk's own descriptor and must be a regular file, and the dst subtree is created and written through
    descriptors opened O_NOFOLLOW with an O_EXCL unpredictable temp renamed by dir fd. A SQLite database is copied as plain bytes
    together with its -wal sidecar (never opened with SQLite, in either direction: the guest's own daemon recovers the pair on
    open, as a real device keeps it), so no guest-controlled schema or row expression is ever parsed or evaluated in this inline
    loop. A file written or changed (or vanished) during the copy waits for next time. One bad file never stops the rest. Returns
    the count. geo_caches opens the guest-writable side with every component O_NOFOLLOW, so no guest-planted link, at any level, is
    followed in either direction. `state` {'budget', 'deadline'} is shared across the whole geo_caches call so the three keys
    together, not each, are bounded in bytes read and wall time: a guest cannot keep the inline runner loop busy; state['room']
    is what the destination may still grow by (DEVICE_CACHE_QUOTA on the save into STATE). state['left'] is set when something
    waits for the next save: a file written just now or changed under the copy, or all there was no time or budget for.
    STYLES_SINCE: the maps' styles and icons (Resources) from before this time stay where they are (geo_caches)."""
    n = 0
    for dirpath, dirnames, filenames, sfd in os.fwalk(dir_fd=src_fd):
        if state['budget'] <= 0 or time.monotonic() > state['deadline']:
            state['left'] = True
            return n   # checked per directory too, so a wide tree of empty directories cannot stall the walk
        rel = '' if dirpath == '.' else dirpath[2:] if dirpath.startswith('./') else dirpath
        if rel == '':
            dirnames[:] = [d for d in dirnames if d != 'private'   # trustd user trust store, not a cache
                           and not _same_entry(_stat_at(sfd, d), _stat_at(dst_fd, d))]   # one folder on both sides: held (hold_caches)
        if (rel.count(os.sep) + 1 if rel else 0) >= DEVICE_CACHE_MAX_DEPTH:
            dirnames[:] = []   # do not descend past the depth cap: a guest cannot make a deep tree stall or crash (RecursionError) the walk
        ddir, ddir_owned = None, False
        try:
            for name in filenames:
                if state['budget'] <= 0 or time.monotonic() > state['deadline']:
                    state['left'] = True
                    return n   # a merge call does strictly bounded work; whatever is left syncs on the next save
                if name.endswith(('-wal', '-shm', '-journal')) or '.new-' in name or '.bak-' in name:
                    continue
                if rel == '' and name == 'private':   # trustd's user trust store is a dir dropped above; never a file of this name either
                    continue
                st = _stat_at(sfd, name)
                if st is None or not stat.S_ISREG(st.st_mode):   # a symlink, FIFO, socket or device is never a cache file
                    continue
                try:
                    wal = _stat_at(sfd, name + '-wal')
                    # Never read a file (or its log) bigger than the cap: a guest could ftruncate a cache file to a huge size and
                    # copying it in the loop would stall the runner or fill STATE. The copy below re-caps on the live descriptor
                    # (a grow-after-this-check is bounded), and the per-call byte budget + wall deadline bound the rest. (No sparse
                    # heuristic: a compressing filesystem such as ZFS gives a real cache file low st_blocks too, so it would drop
                    # genuine caches.)
                    if st.st_size > DEVICE_CACHE_MAX_FILE or (wal is not None and wal.st_size > DEVICE_CACHE_MAX_FILE):
                        continue
                    new = max(st.st_mtime, wal.st_mtime if wal else st.st_mtime)
                    if rel == 'Resources' and new < styles_since:
                        continue
                    if time.time() - new < 2:
                        state['left'] = True
                        continue
                    if ddir is None:   # descend into (and create) the matching dst directory the first time a file needs it
                        cur = dst_fd
                        try:
                            for part in (rel.split(os.sep) if rel else []):
                                if _stat_at(cur, part) is None:   # a directory made is charged, and none is made once full
                                    if state['room'] < DEVICE_CACHE_ENTRY:
                                        raise OSError('the device cache is full')
                                    with contextlib.suppress(FileExistsError):
                                        os.mkdir(part, 0o700, dir_fd=cur)
                                    state['room'] -= DEVICE_CACHE_ENTRY
                                nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=cur)
                                if cur != dst_fd:
                                    os.close(cur)
                                cur = nxt
                        except OSError:
                            if cur != dst_fd:
                                os.close(cur)
                            raise
                        ddir, ddir_owned = cur, cur != dst_fd   # owned (to close) only when a new fd was opened
                    b, bwal = _stat_at(ddir, name), _stat_at(ddir, name + '-wal')
                    have = max((s.st_mtime for s in (b, bwal) if s), default=0)
                    if have + 0.01 >= new:
                        continue
                    if (grow := _cost(st) + _cost(wal) - _cost(b) - _cost(bwal)) > state['room'] or any(
                            x and not stat.S_ISREG(x.st_mode) for x in (b, bwal)):
                        continue   # the device's cache is full, or a non-regular file holds the name: the guest keeps its own copy
                    # O_NONBLOCK so a guest FIFO (planted, or raced in after the stat above) never blocks the open; fstat then
                    # confirms a regular file. Without this a FIFO here would hang the whole runner loop (the 4.38.12 failure).
                    sfile = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=sfd)
                    tmp = tmpwal = None
                    try:
                        if not stat.S_ISREG(os.fstat(sfile).st_mode):
                            continue
                        # (mode & 0o755) | 0o600: no setuid/setgid/sticky, nothing group/world-writable, and always readable back.
                        read_counter = [0]
                        try:
                            tmp = _copy_fd(sfile, ddir, name, (st.st_mode & 0o755) | 0o600, new, DEVICE_CACHE_MAX_FILE, read_counter)
                        finally:
                            state['budget'] -= read_counter[0]   # charged even when the copy raised (grew past the cap), so a race cannot exceed it
                        # A SQLite database is NEVER opened here: its committed WAL frames are copied as a plain -wal sidecar and the
                        # guest's own daemon recovers them on open, exactly as a real device keeps the pair. Opening the guest db in
                        # this inline loop (even just to checkpoint) would parse the guest's whole schema -- up to ~1 GiB of CREATE
                        # text, ~140 s and tens of GB of RAM -- and stall or OOM the runner. So there is no SQLite, no fold, no check.
                        if wal is not None:
                            wfd = os.open(name + '-wal', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=sfd)
                            try:
                                wst = os.fstat(wfd)
                                if stat.S_ISREG(wst.st_mode) and wst.st_size <= DEVICE_CACHE_MAX_FILE:   # skip a FIFO or oversized log
                                    tmpwal = '.%s-wal.new-%s' % (name, secrets.token_hex(8))
                                    twfd = os.open(tmpwal, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=ddir)
                                    try:
                                        remaining = wst.st_size
                                        while remaining > 0 and (chunk := os.read(wfd, min(1 << 20, remaining))):
                                            _write_all(twfd, chunk)
                                            remaining -= len(chunk)
                                            state['budget'] -= len(chunk)
                                        os.utime(twfd, (new, new))
                                    finally:
                                        os.close(twfd)
                            finally:
                                os.close(wfd)
                        if _sig(_stat_at(sfd, name)) != _sig(st) or _sig(_stat_at(sfd, name + '-wal')) != _sig(wal):
                            state['left'] = True
                            raise OSError('source changed or vanished during copy')   # torn snapshot (ctime cannot be forged): next time
                        for suffix in ('-wal', '-shm', '-journal'):   # DST's old sidecars must not attach to the freshly installed file
                            with contextlib.suppress(OSError):
                                os.unlink(name + suffix, dir_fd=ddir)
                        os.rename(tmp, name, src_dir_fd=ddir, dst_dir_fd=ddir)
                        tmp, state['room'] = None, state['room'] - grow   # charged once installed, whatever the log's rename does
                        if tmpwal is not None:   # keep the committed log beside the db so the guest's SQLite recovers it on open
                            os.rename(tmpwal, name + '-wal', src_dir_fd=ddir, dst_dir_fd=ddir)
                            tmpwal = None
                        n += 1
                    except OSError:
                        for leftover in (tmp, tmpwal):
                            if leftover:
                                with contextlib.suppress(OSError):
                                    os.unlink(leftover, dir_fd=ddir)
                    finally:
                        os.close(sfile)
                except OSError:
                    continue
        finally:
            if ddir_owned:
                with contextlib.suppress(OSError):
                    os.close(ddir)
    return n


def carry_device_data(prefix, archived, home='Users/runner', kept=None):
    """cv-flake-01: move DEVICE_CACHES (or the folders KEPT names) from the archived home into the new one (trustd keeps them open; pruned under it: TLS -9807).
    The prefix is guest-writable: only the noted archive, components opened without following a link, only a real directory moves."""
    kept = DEVICE_CACHES if kept is None else kept
    out, fds = dict.fromkeys(kept, 'none'), []
    def walk(fd, parts, create=False):
        for part in parts:
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, 0o700, dir_fd=fd)
            fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            fds.append(fd)
        return fd
    try:
        fds.append(guest_dir(guest_root(prefix), prefix))
        got = _open_archive(fds[0], prefix, archived)
        if got is None:
            return out
        fds.extend(got[::2])
        new_home = walk(fds[0], home.split('/'))
        for key, rel in kept.items():
            try:
                src = walk(got[2], rel.parts[:-1])
                if stat.S_ISDIR(os.stat(rel.name, dir_fd=src, follow_symlinks=False).st_mode):
                    dst = walk(new_home, rel.parts[:-1], create=True)
                    try:
                        os.rename(rel.name, rel.name, src_dir_fd=src, dst_dir_fd=dst)
                    except OSError as error:
                        if error.errno != errno.EBUSY:
                            raise
                        # held on disk (hold_caches): a mount cannot be renamed, the folder around it can. It goes over whole, in place
                        # of the empty one just made, and what else it holds goes back to the archive.
                        above, name = Path(*rel.parts[:-2]), rel.parts[-2]
                        old, new = walk(got[2], above.parts), walk(new_home, above.parts)
                        os.rename(name, name, src_dir_fd=old, dst_dir_fd=new)
                        moved, back = walk(new, [name]), walk(old, [name], create=True)
                        for other in set(os.listdir(moved)) - {rel.name}:
                            os.rename(other, other, src_dir_fd=moved, dst_dir_fd=back)
                    out[key] = 'carried'
            except FileNotFoundError:
                pass
            except OSError as error:
                out[key] = 'error ' + repr(error)[:200]
    except OSError as error:
        out = {key: how if how == 'carried' else 'error ' + repr(error)[:200] for key, how in out.items()}
    finally:
        list(map(os.close, fds))
    return out


def _guest_cache_dir(users, rel, fds, create=False):
    """SEC-geocache: a directory fd for the guest home's DEVICE_CACHES folder `rel`, with no component a link the guest could have
    planted. The ENTIRE guest-writable region is below the device prefix (<prefix>/Users/runner/...), so the prefix is opened as
    the trusted anchor and then every component under it -- Users, runner, and each part of rel -- is opened O_NOFOLLOW from the
    one before (created first when `create`). A missing folder gives None; a symlink or non-directory anywhere raises OSError (the
    caller records it as refused), so no guest-planted link at ANY level
    -- including Users above the home, which the guest can also write -- is followed. (The guest is uid 1000 with no privilege to
    mount, so a non-symlink cross-mount escape is not possible; the runner's own bind mounts under the home are real directories and
    open normally.) The caller closes the fds."""
    users = Path(users)
    prefix = users.parents[1]                     # <prefix>/Users/runner -> <prefix> (trusted: above the guest-writable region)
    parts = users.parts[len(prefix.parts):] + rel.parts   # Users, runner, then the cache path
    try:
        fd = guest_dir(guest_root(prefix), prefix)   # SEC-H2: the prefix is below the guest's write root, not above it
        fds.append(fd)
        for part in parts:
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, 0o700, dir_fd=fd)
            fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            fds.append(fd)
    except FileNotFoundError:
        return None
    return fd


def _guest_cache_refused(out, key, rel, opener):
    """OPENER's folder fd, or None: missing, or a link or non-folder on the way, which is named in OUT['refused'] (KEY 'none')"""
    try:
        return opener()
    except OSError as error:
        out.setdefault('refused', []).append({'key': key, 'path': str(rel), 'why': errno.errorcode.get(error.errno, str(error.errno))})
        return None


def map_store_seed(base, guest, own):
    """The maps this machine keeps for every phone (BASE, tools/frostline_map_store.py) come into the open, new GeoServices folder GUEST,
    before the app's own: a link for each style and icon, as nobody may write there and geod only reads them or puts another in the place of
    one, and its lists as copies, unless those the app has (the folder OWN) are later. -> files linked"""
    maps, fds = _load_tool('frostline_map_store'), []
    try:
        fds.append(os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC))
        with contextlib.suppress(FileExistsError):
            os.mkdir(maps.RESOURCES, 0o700, dir_fd=guest)
        fds.append(os.open(maps.RESOURCES, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=guest))
        fds.append(os.open(maps.RESOURCES, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fds[0]))
        linked = 0
        for name in sorted(os.listdir(fds[2])):
            if (st := _stat_at(fds[2], name)) is None or not stat.S_ISREG(st.st_mode):
                continue
            if not st.st_mode & 0o400:   # geod reads it through the link
                os.chmod(name, 0o400, dir_fd=fds[2])
            with contextlib.suppress(FileExistsError):   # a home that has some already
                os.symlink('/Volumes/SystemRoot%s/%s/%s' % (base, maps.RESOURCES, name), name, dir_fd=fds[1])
                linked += 1
        when = maps.came(Path(base))
        if when >= max((st.st_mtime for n in maps.LISTS if (st := _stat_at(None, Path(own) / n))), default=0):   # as one set, with one time
            for name in [n for n in maps.LISTS if (st := _stat_at(fds[0], n))]:
                if not st.st_mode & 0o400:
                    os.chmod(name, 0o400, dir_fd=fds[0])
                fds.append(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fds[0]))
                os.rename(_copy_fd(fds[-1], guest, name, 0o600, when, DEVICE_CACHE_MAX_FILE, [0]), name, src_dir_fd=guest, dst_dir_fd=guest)
        return linked
    finally:
        for fd in fds:
            os.close(fd)


def map_fill_device(env, tags, screen):
    """-> (env, tags) for the device host of the phone that fetches the maps of this machine (map_fill). It never has a generation, so the
    device host runs the daemons that fetch them, and tells them the SCREEN of the phone (record's screen_scale), which a generation's
    DisplayHost does otherwise: without it geod fetches every icon at a scale that no phone has."""
    names = ('SIMULATOR_MAINSCREEN_WIDTH', 'SIMULATOR_MAINSCREEN_HEIGHT', 'SIMULATOR_MAINSCREEN_SCALE')
    values = [*screen['display_px'], screen['app']] if screen else []
    return dict(env, **{n: str(v) for n, v in zip(names, values)}), tags + ',mapspushd,geod,configd_sim'


def map_fill(users, cache_dir, control, runtime, seconds=60, first=20):
    """A phone on which no app runs fetches the maps of this machine (`frostline setup --maps`): Apple's own mapspushd, started with it, asks
    geod for its tile group. CACHE_DIR, this start's own, gets them once geod has written the last list and nothing waits to be copied; then
    CONTROL/map-fill.json says so, with the RUNTIME (its receipt's sha256) they are for. A machine without a way to Apple is known by the
    FIRST seconds, in which nothing comes. -> what it says"""
    t0, out, got = time.monotonic(), {'ok': False, 'runtime': runtime}, None
    while time.monotonic() - t0 < seconds and not (control / 'teardown').exists():
        left = []
        got = geo_caches(users, cache_dir, seed=False, keys=['GeoServices'], left=left)
        if not left and all((Path(cache_dir) / 'GeoServices' / n).is_file() for n in _load_tool('frostline_map_store').NEEDED):
            out['ok'] = True
            break
        if time.monotonic() - t0 > first and not left and not (Path(cache_dir) / 'GeoServices').is_dir():
            break
        time.sleep(0.5)
    out.update(seconds=round(time.monotonic() - t0, 1), last=got if not out['ok'] else None)
    tmp = control / '.map-fill.json.tmp'
    tmp.write_text(json.dumps(out) + '\n')
    tmp.rename(control / 'map-fill.json')
    return out


def geo_caches(users, cache_dir, seed=True, keys=None, left=None, dropped=None, base=None):
    """DEVICE_CACHES (or `keys`): device -> home at launch (seed), home -> device during and after it. {name: files copied | 'none' | 'held'
    (on disk, one folder on both sides: hold_caches) | 'error ...'}
    LEFT: a list that gets an entry when the next save has something to do already (device_cache_merge).
    DROPPED: a list that gets an entry for a held cache a save found too big and emptied (drop_held_cache).
    BASE: the maps of this machine that a home gets before the app's own (map_store_seed), counted as 'maps'. Styles and icons that the app
    fetched before those came are of no use beside them and stay in its store: some 46 MB that each start would hold in the phone's memory."""
    out = {}
    # One byte budget and wall deadline for the whole call, shared by all three keys, so a guest cannot keep the inline runner loop busy.
    state = {'budget': DEVICE_CACHE_MAX_BYTES, 'deadline': time.monotonic() + DEVICE_CACHE_MAX_SECONDS,
             'room': float('inf')}
    state['room'] = state['room'] if seed else DEVICE_CACHE_QUOTA - _cache_use(cache_dir, state['deadline'])
    if dropped is not None and float('-inf') < state['room'] < 0:   # a copy never makes the store this big: the phone wrote there itself
        try:
            drop_biggest_held(users, cache_dir, dropped)
        except Exception as error:   # noqa: BLE001 - a cache only: never ends a running phone
            dropped.append({'key': None, 'why': 'not emptied: ' + repr(error)[:200], 'freed_mib': 0, 'wall': round(time.time(), 1)})
    for key, rel in ((k, DEVICE_CACHES[k]) for k in keys or DEVICE_CACHES):
        fds = []
        try:
            # The guest-writable home side is a link-free fd; the device side (cache_dir, in STATE) is the box's own, not guest-writable.
            device = Path(cache_dir) / key
            if seed:
                first, since = base if key == 'GeoServices' else None, 0
                if not device.is_dir() and first is None:   # nothing to seed -> create nothing in the home
                    out[key] = 'none'
                    continue
                guest = _guest_cache_refused(out, key, rel, lambda: _guest_cache_dir(users, rel, fds, create=True))
                if guest is None:
                    out[key] = 'none'
                    continue
                if first is not None:
                    try:
                        out['maps'] = map_store_seed(first, guest, device)
                        since = _load_tool('frostline_map_store').came(Path(first))
                    except Exception as error:   # noqa: BLE001 - geod fetches what is not there; the app's own still come
                        out['maps'] = 'error ' + repr(error)[:200]
                    if not device.is_dir():
                        out[key] = 0
                        continue
                dev_fd = os.open(device, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
                fds.append(dev_fd)
                if _same_entry(os.fstat(guest), os.fstat(dev_fd)):
                    out[key] = 'held'
                    continue
                out[key] = device_cache_merge(dev_fd, guest, state, since)   # seed: device STATE -> guest home
            else:
                guest = _guest_cache_refused(out, key, rel, lambda: _guest_cache_dir(users, rel, fds, create=False))
                if guest is None:
                    out[key] = 'none'
                    continue
                device.mkdir(parents=True, exist_ok=True)
                dev_fd = os.open(device, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
                fds.append(dev_fd)
                if _same_entry(os.fstat(guest), os.fstat(dev_fd)):   # nothing to copy: the phone writes there itself (hold_caches)
                    out[key] = 'held'
                    continue
                out[key] = device_cache_merge(guest, dev_fd, state)   # save: guest home -> device STATE
        except Exception as error:   # noqa: BLE001 - a cache only: never fails a launch
            out[key] = 'error ' + repr(error)[:200]
        finally:
            for fd in fds:
                with contextlib.suppress(OSError):
                    os.close(fd)
    if left is not None and state.get('left'):
        left.append(True)
    return out


def _cache_folder(top, parts, fds, create=False):
    """fd of TOP/PARTS, a folder of this account reached without following a link below TOP (made 0700 with CREATE); noted in FDS"""
    fds.append(os.open(top, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC))
    for part in parts:
        if create:
            with contextlib.suppress(FileExistsError):
                os.mkdir(part, 0o700, dir_fd=fds[-1])
        try:
            fds.append(os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fds[-1]))
        except PermissionError:   # a phone closed it
            fds.append(_load_tool('frostline_openat').open_own(fds[-1], part))
    if os.fstat(fds[-1]).st_uid != os.getuid():
        raise PermissionError(errno.EPERM, 'a folder of another owner', str(Path(top, *parts)))
    return fds[-1]


def held_cache_fault(fd):
    """why the cache folder open on FD, which a phone's processes wrote, is not to be used again, or None: only plain folders and files
    of this account, no deeper than DEVICE_CACHE_MAX_DEPTH, together within DEVICE_CACHE_QUOTA. Walked by descriptor, no link followed,
    nothing opened but folders, and no more than DEVICE_CACHE_MAX_FILES asked for: a start waits for this, and a cold disk gives a few
    hundred a second."""
    use = seen = 0
    for where, dirs, files, dfd in os.fwalk(dir_fd=fd, follow_symlinks=False):
        if where.count(os.sep) > DEVICE_CACHE_MAX_DEPTH:
            return 'folders nested deeper than %d' % DEVICE_CACHE_MAX_DEPTH
        seen += len(dirs) + len(files)
        if seen > DEVICE_CACHE_MAX_FILES:
            return 'it holds more than %d files and folders' % DEVICE_CACHE_MAX_FILES
        for name in dirs + files:
            st = _stat_at(dfd, name)
            if st is None:   # gone meanwhile
                continue
            if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)) or st.st_uid != os.getuid():
                return 'it holds something that is no plain file or folder of this account: %s' % name[:80]
            need = 0o600 if stat.S_ISREG(st.st_mode) else 0o700
            if st.st_mode & need != need:
                return 'it holds something closed to this account: %s' % name[:80]
            use += _cost(st) if stat.S_ISREG(st.st_mode) else DEVICE_CACHE_ENTRY
        if use > DEVICE_CACHE_QUOTA:
            return 'it holds more than %d MiB' % (DEVICE_CACHE_QUOTA >> 20)
    return None


def drop_held_cache(fd, key, why, dropped, seconds=5):
    """empty the cache folder open on FD (not what another file system holds in it: the phone's own `private`) and say so in DROPPED"""
    freed = _load_tool('frostline_openat').empty_folder(fd, seconds)   # a running phone may go on making files
    dropped.append({'key': key, 'why': why, 'freed_mib': freed >> 20, 'wall': round(time.time(), 1)})


def drop_biggest_held(users, cache_dir, dropped):
    """a running phone's kept caches hold more than DEVICE_CACHE_QUOTA together, or a folder nobody can look into: the biggest held one is
    emptied. A daemon with a file of it open goes on with that file; when it starts again it finds an empty folder, as at a first launch,
    and fetches its cache again."""
    held = []
    try:
        for key, (kept, rel, _) in HELD_CACHES.items():
            fds = []
            with contextlib.suppress(OSError):
                use = _cache_use(Path(cache_dir) / kept, time.monotonic() + 5)   # before a folder a phone closed is opened below
                fd = _cache_folder(cache_dir, kept.parts, fds)
                seen = guest_lstat(guest_root(Path(users).parents[1]), Path(users) / rel)
                if _same_entry(seen, os.fstat(fd)):
                    held.append((use, key, os.dup(fd)))
            for f in fds:
                os.close(f)
        if held:
            _, key, fd = max(held)
            why = held_cache_fault(fd) or 'the caches of an app hold more than %d MiB together, this one the most' % (DEVICE_CACHE_QUOTA >> 20)
            drop_held_cache(fd, key, 'while the phone ran: ' + why, dropped)
    finally:
        for _, _, fd in held:
            os.close(fd)


def empty_set_aside(store):
    """what hold_caches set aside in STORE goes while the phone runs, after everything else that asks for a processor, and in a tenth of the
    time: at full speed the disk had no room for the phone (MEASURED: 300,000 files on a disk of 500 requests a second, `up` 76 s and no
    secure connection for a minute). What is left when the phone ends goes with its next start, or with the app's data"""
    with contextlib.suppress(OSError):
        os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 19)
    for name in os.listdir(store):
        if name.startswith(SET_ASIDE):
            with contextlib.suppress(OSError):
                _load_tool('frostline_openat').remove_folder(Path(store) / name, rest=9)


def hold_caches(channel, users, store, cache_dir, dropped, keys=tuple(HELD_CACHES)):
    """Before a process of the phone runs: the app's kept caches of HELD_CACHES become the folders its trustd and geod use, where they
    lie on disk (CACHE_DIR in the app's STORE), not a copy in the phone's memory (MEASURED: 118 of the 152 MiB of a phone's own folder).
    The supervisor of this launch makes the mounts; it is told a cache's name and nothing else (CHANNEL, frostline_tree.ViewMounts.hold).
    A kept folder that is not sound is emptied first (DROPPED). One that is not empty after a second is set aside whole and the phone gets a
    new one: no start waits for it, and nothing of it is mounted. A saved home from before this, or a copy of one, still has the caches in
    it: they are copied out once. -> {key of KEYS: 'held' | why not}; what is not held is copied in and out as before (geo_caches)."""
    out = {}
    for key, (kept, rel, ask) in ((k, HELD_CACHES[k]) for k in keys):
        fds, place = [], Path(cache_dir).relative_to(store).parts + kept.parts
        try:
            fd = _cache_folder(store, place, fds, create=True)
            os.fchmod(fd, 0o700)   # one made before under a umask that lets the group write is not mounted as it is
            if (why := held_cache_fault(fd)) is not None:
                drop_held_cache(fd, key, why, dropped, seconds=1)
                if os.listdir(fd):
                    os.rename(kept.name, SET_ASIDE + os.urandom(8).hex(), src_dir_fd=fds[-2], dst_dir_fd=fds[0])
                    dropped[-1]['set_aside'] = True
                    fd = _cache_folder(store, place, fds, create=True)
            if not set(os.listdir(fd)) - {'private'}:
                home = next((h for h in ('home', 'home.old') if (Path(store) / h).is_dir()), None)
                with contextlib.suppress(OSError):   # none there
                    old = _cache_folder(store, (home or 'home', *rel.parts), fds)
                    device_cache_merge(old, fd, {'budget': DEVICE_CACHE_MAX_BYTES, 'deadline': time.monotonic() + 60, 'room': DEVICE_CACHE_QUOTA})
            groot = guest_root(Path(users).parents[1])
            guest_mkdir(groot, users / rel, parents=True, exist_ok=True)
            import socket
            with socket.socket(fileno=os.dup(channel.fileno())) as sock:
                sock.sendall(json.dumps(['hold', ask]).encode())
                code, why = json.loads(sock.recv(1 << 16) or '[1, "the supervisor went away"]')
            seen = guest_lstat(groot, users / rel)
            held = seen is not None and os.path.samestat(seen, os.fstat(fd))
            out[key] = 'held' if held else 'no: ' + (str(why).strip()[-300:] or 'code %s' % code)
        except Exception as error:   # noqa: BLE001 - a cache only: never fails a launch
            out[key] = 'no: ' + repr(error)[:300]
        finally:
            for f in fds:
                with contextlib.suppress(OSError):
                    os.close(f)
    return out


def restore_saved(args, record, channel, prefix, users, seeded, geo_dir):
    """What the app saved comes to its new home USERS, before a process of the phone runs: the caches that stay on disk in their places
    (hold_caches), the saved home, then a copy of the caches that do not. After the first, CHANNEL, on which alone a mount can be asked
    for, is closed. A phone claimed from the warm pool copies: its processes run already. SEEDED: the names the runner itself put there.
    With maps of this machine (--map-store) the phone's styles and icons are links to them, in a folder of its own: next to nothing to hold."""
    held, maps = [], getattr(args, 'map_store', None) if geo_dir is not None else None
    if channel is not None:
        if (geo_dir is not None and args.app_data_store and not args.standby_claim and geo_dir == Path(args.app_data_store) / APP_GEO_CACHE
                and fl_switch('FROSTLINE_HELD_CACHES') != '0'):
            record['held_caches'] = hold_caches(channel, users, args.app_data_store, geo_dir, record.setdefault('held_caches_dropped', []),
                                                [k for k in HELD_CACHES if maps is None or k != 'GeoServices'])
            held = [home for ours, (_, home, _) in HELD_CACHES.items() if record['held_caches'].get(ours) == 'held']
            with contextlib.suppress(OSError):   # this start's, or one that an earlier phone did not finish
                if any(name.startswith(SET_ASIDE) for name in os.listdir(args.app_data_store)):
                    threading.Thread(target=empty_set_aside, args=(args.app_data_store,), name='set-aside', daemon=True).start()
        channel.close()
    held += [HELD_CACHES['GeoServices'][1]] if maps is not None else []   # its links are made anew, never restored
    if args.app_data_store:   # canon4.25 goal 1: after the seed is taken, so relaunch --clear-state still returns to the seed
        try:
            record['app_data'] = app_data_restore(users, args.app_data_store, seeded, prefix, held=held)
        except Exception as error:   # noqa: BLE001 - a broken saved tree never fails the launch; nothing is saved over it
            record['app_data'] = {'store': str(args.app_data_store), 'restore': 'skipped', 'why': repr(error)[:300]}
            guest_write(guest_root(prefix), Path(prefix) / '.frostline-appdata.json', json.dumps(record['app_data']) + '\n')
    if geo_dir is not None:   # lab 2 t147: geod's cache is the device's (MapKit attribution on a cleared or new app, and tests)
        record['geo_cache'] = geo_caches(users, geo_dir, base=maps)


def geo_cache_dir(args, store=None):
    """lab 2 t147: the app's own GEO cache directory for this launch (frostline's --geo-cache-dir; for a standby claim, the one in
    the claimed app's saved-data STORE), or None (no app store, an overlay, or FROSTLINE_GEO_DEVICE_CACHE=0)."""
    if fl_switch('FROSTLINE_GEO_DEVICE_CACHE') == '0' or getattr(args, 'dev_overlay_snapshot', None) is not None:
        return None
    if store is not None:
        return Path(store) / APP_GEO_CACHE
    return Path(args.geo_cache_dir) if getattr(args, 'geo_cache_dir', None) else None


def claim_geo_cache(args, store, current, control):
    """a standby claim's GEO cache directory: the claimed app's own, in its saved-data STORE (geo_cache_dir). The standby's
    throwaway CURRENT (launch.py geo_cache_flags: CONTROL/geo-cache, host-owned) is removed, never seeded from nor saved to a store."""
    claimed = geo_cache_dir(args, store)
    if current is not None and Path(current) == Path(control) / APP_GEO_CACHE and Path(current) != claimed:
        shutil.rmtree(current, ignore_errors=True)
    return claimed


def reset_device_time_env(env):
    """L3-0360: an explicit unscaled launch must not inherit an earlier device's clock parameters.

    Empty values also stop execve's device-environment inheritance while selecting the kernel's default clock.
    A requested time scale overwrites these with its fresh scale and epochs later in launch preparation.
    """
    for key in ('FROSTLINE_TIME_SCALE', 'FROSTLINE_TIME_EPOCH_NS', 'FROSTLINE_TIME_EPOCH_REAL_NS', 'FROSTLINE_TIME_PAGE'):
        env[key] = ''
        os.environ[key] = ''


def cold_prefetch(roots, workers=16, max_entries=60000, max_advise=256 << 20, look_s=0.05, quick=1000, walked=None, walked_s=0.15):
    """canon4.33 goal 3 (cold launch): the runner's preparation walks several trees one entry at a time: the runtime composition
    (the runtime-before verdict's tree identity, ~1,000 entries), the additions tree (additions.verify hashes every resource),
    the app bundle and its saved data. On a cold page cache each walk waits for one disk read at a time (MEASURED canon4.33,
    settled D4ps_v6 VMs, kits 4.31 and 4.32 alike: launch start -> app process 4.8-5.2 s cold vs 1.6 s warm; under strace the
    runtime composition alone took 1.5 s). This walks the same roots at the start of preparation, in parallel worker threads when the
    disk is slow, so the later sequential walks find their metadata cached: lstat only, never following links; roots marked advise also get
    POSIX_FADV_WILLNEED readahead for their regular files (bounded). It reads nothing the runner does not read anyway, changes
    nothing and is never waited for. FROSTLINE_COLD_PREFETCH=0 = off. Returns its live stats dict (filled in as it runs).
    One thread begins. Every LOOK_S it is asked how far it came: fewer than QUICK entries since the last time are a disk that is waited
    for, and the other workers start. In memory one thread does the whole walk in that time, and sixteen only waited for each other's
    interpreter lock, at every warm start (MEASURED on 8 CPUs: 0.30 s of CPU with sixteen, 0.03 with one).
    WALKED: (root, ended) of a tree that a program of its own walks already; ended(seconds) waits for that and says whether it has ended.
    In memory it has within WALKED_S, and the tree is not walked a second time; else the disk is slow, and all workers help."""
    import queue
    stats = {'roots': [str(r) for r, _ in roots], 'workers': 1, 'dirs': 0, 'entries': 0, 'advised_bytes': 0,
             'errors': 0, 'seconds': None, 'truncated': False}
    if fl_switch('FROSTLINE_COLD_PREFETCH') == '0':
        stats['off'] = True
        return stats
    q, lock, t0 = queue.Queue(), threading.Lock(), time.monotonic()
    for root, advise in roots:
        q.put((str(root), advise))

    def work():
        while True:
            item = q.get()
            if item is None:
                return
            d, advise = item
            try:
                with os.scandir(d) as it:
                    for e in it:
                        st = e.stat(follow_symlinks=False)
                        with lock:
                            stats['entries'] += 1
                            over = stats['entries'] > max_entries
                            if over:
                                stats['truncated'] = True
                        if over:
                            break
                        if stat.S_ISDIR(st.st_mode):
                            q.put((e.path, advise))
                        elif advise and stat.S_ISREG(st.st_mode) and st.st_size:
                            with lock:
                                ok = stats['advised_bytes'] + st.st_size <= max_advise
                                if ok:
                                    stats['advised_bytes'] += st.st_size
                            if ok:
                                fd = os.open(e.path, os.O_RDONLY | os.O_NOFOLLOW)
                                try:
                                    os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_WILLNEED)
                                finally:
                                    os.close(fd)
                with lock:
                    stats['dirs'] += 1
            except OSError:
                with lock:
                    stats['errors'] += 1
            finally:
                q.task_done()

    def begin(count):
        for _ in range(count):
            threading.Thread(target=work, name='cold-prefetch', daemon=True).start()

    def coordinate():
        seen = 0
        while stats['workers'] < workers:
            with q.all_tasks_done:
                if not q.unfinished_tasks or q.all_tasks_done.wait(look_s):
                    break
            if stats['entries'] - seen < quick:
                stats['workers'] = workers
                begin(workers - 1)
            seen = stats['entries']
        if walked is not None and not walked[1](max(0.0, t0 + walked_s - time.monotonic())):
            stats['roots'].append(str(walked[0]))
            q.put((str(walked[0]), False))
            begin(workers - stats['workers'])
            stats['workers'] = workers
        q.join()
        stats['seconds'] = round(time.monotonic() - t0, 3)
        for _ in range(stats['workers']):
            q.put(None)

    begin(1)
    threading.Thread(target=coordinate, name='cold-prefetch-join', daemon=True).start()
    return stats


def transfer_manifest(transfer, receipt):
    """path -> entry of the runtime closure manifest in TRANSFER/manifest.jsonl, which must hash as RECEIPT pins (frozen hello's
    load_manifest reads the kit's manifest.jsonl.xz; an installed box reads derive's uncompressed copy)."""
    raw = (Path(transfer) / receipt['manifest']['name']).read_bytes()
    if hashlib.sha256(raw).hexdigest() != receipt['manifest']['sha256']:
        raise RuntimeError('runtime transfer manifest does not match its receipt')
    return {e['path']: e for e in map(json.loads, raw.decode().splitlines()) if 'path' in e}


def darlingserver_nofile(value):
    """canon4.35.3: the soft RLIMIT_NOFILE darlingserver starts with. It holds one socket per client thread plus memory entries,
    out-of-line buffers and pidfds: about 950 fds at the CompatProbe peak (one device, 8 cores; MEASURED, FDGATE-4.35.2), over
    the inherited soft 1,024, so a send or accept failed with EMFILE and the app stopped in libxpc. Upstream Darling raises
    darlingserver's limit itself, but not in the --unprivileged-prefix mode Frostline runs. The default 65,536 is about 65 times
    the measured peak (the kernel grows a process's descriptor table only as it uses it). darlingserver waits with epoll only
    (no select() or FD_SET; audit in canon/docs/verdict.md canon4.35.3) and starts no children in that mode, so only it gets
    the raise: the app keeps APP_LIMITS' 4096 and the daemons the inherited limit. Soft limit only, capped at the hard limit.
    DARLINGSERVER_NOFILE=<n> sets it, 0 keeps the inherited limit (runner env, or FROSTLINE_CHILD_ENV_DARLINGSERVER_NOFILE on
    the installed route)."""
    import resource
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    rec = {'inherited_soft': soft, 'hard': 'unlimited' if hard == resource.RLIM_INFINITY else hard,
           'switch': value or None, 'default': DARLINGSERVER_NOFILE_DEFAULT, 'soft': None}
    if value == '0':
        rec['why'] = 'DARLINGSERVER_NOFILE=0: the inherited limit is kept'
        return rec
    try:
        want = int(value) if value else DARLINGSERVER_NOFILE_DEFAULT
    except ValueError:
        want = 0
    if want < 1:
        raise SystemExit('DARLINGSERVER_NOFILE wants a number of descriptors, or 0 to keep the inherited limit (got %r)' % value)
    rec['soft'] = want if hard == resource.RLIM_INFINITY else min(want, hard)
    return rec


def darlingserver_task_fd_cap(value, soft):
    """lab 2 t132: D188's per-task cap on darlingserver fds held by shared memory descriptors (DARLINGSERVER_TASK_FD_CAP) follows
    darlingserver's soft fd limit. D188 sized its default, 512, as half of the 1,024 limit darlingserver had then; canon4.35.3
    raised the limit to 65,536 (darlingserver_nofile) but the cap stayed 512. Every memory entry an app makes holds one memfd
    in darlingserver until its last port goes away, and Core Animation makes one per backing store it shares with the render
    server. With apps drawing at 3x (#630), a test app's home plus one detail page reached the cap (MEASURED lab 2 t132,
    darlingserver memfds 267 -> 534 and flat from then on; at 1x 256 -> 419 and moving): every later entry was refused, so
    text the app drew after that never reached the screen (stale labels, a home with no text after back). The cap is now a
    sixteenth of the soft limit (4,096 at 65,536): about 7x the measured need (534-612) while one leaking app still cannot pin
    most of the memfd budget (D188's purpose); D200's server-wide budget (soft limit minus its reserve) still guards
    darlingserver itself. DARLINGSERVER_TASK_FD_CAP=<n> sets it (0 = no cap), as before; with no raised limit (DARLINGSERVER_NOFILE=0) the
    darlingserver default stays. darlingserver inherits this runner's environment."""
    rec = {'switch': value or None, 'darlingserver_soft_nofile': soft}
    if value:
        try:
            cap = int(value)
        except ValueError:
            raise SystemExit('DARLINGSERVER_TASK_FD_CAP wants a number of descriptors, or 0 for no cap (got %r)' % value)
        rec['why'] = 'DARLINGSERVER_TASK_FD_CAP set'
    elif soft:
        cap = max(512, soft // 16)
        rec['why'] = 'a sixteenth of the darlingserver soft fd limit'
    else:
        rec['why'] = 'no raised limit: darlingserver default (512)'
        return rec
    os.environ['DARLINGSERVER_TASK_FD_CAP'] = str(cap)
    rec['cap'] = cap
    return rec


def darlingserver_nofile_argv(argv, soft):
    """canon4.35.3: prlimit's soft-only --nofile=<soft>: in darlingserver's own LIMITS prefix (taskset -c CPUS prlimit --as=N --
    nice ...); prlimit applies it to itself and keeps it across the exec of nice and darlingserver."""
    i = argv.index('prlimit') + 1
    return argv[:i] + ['--nofile=%d:' % soft] + argv[i:]


FRAME_STEP_OFF = 'frostline-frame-step.off.json'   # CONTROL: why a launch started without frame stepping
FRAME_STEP_ON = 'frostline-frame-step.on.json'     # CONTROL: the runner set frame stepping up (DisplayHost's part is display.step)
FRAME_STEP_BOX_OFF = ('frame stepping is turned off on this box by its admin', 'box-off')


def frame_step_core_refusal(core):
    if 'live-time-page' not in ((core or {}).get('capabilities') or ()):
        return 'the core does not declare live-time-page (D251): its clocks cannot be held', 'core-lacks-d251'
    return None


def frame_step_auto_refusal(args, core, guard_enabled, guard_file, page_path):
    """live frame step: (why, code) when this launch cannot start with the frame-step pieces present, else None. They are idle
    until a take (DisplayHost parks nothing while the control page says take 0; the time page runs at the starting scale), so
    unless the box says off every device that can have them gets them, and `frame freeze` / `take --frame-step` work on it
    without a relaunch. Each process reads FROSTLINE_TIME_PAGE and FROSTLINE_FRAME_STEP once, at its start, so they cannot be
    added to a running device. The core comes first: on an older core no other change helps.
    Idle cost, which is why this is on by default: with 1 s rest slices (TimePage), MEASURED 12-03 per device at 1, 8 and 16
    devices, 405-500 wakeups/s and 0.021-0.026 cores (at 100 ms: 1,720-1,810, 0.032-0.037; no page: 410-490, 0.021-0.026)."""
    old_core = frame_step_core_refusal(core)
    if old_core:
        return old_core
    if getattr(args, 'xct', None):
        return 'a UI-test run (frostline test xctest) does not take frame steps', 'xct'
    if int(args.time_scale) != 1:
        return ('this device started at time scale %d; automatic frame stepping needs a start at real time'
                % int(args.time_scale)), 'time-scale'
    if not guard_enabled or not Path(guard_file).is_file():
        return 'this launch has no Landlock guest launcher, which the time page requires', 'no-guard'
    if len(os.fsencode(str(page_path))) > 280:
        return 'the time-page path exceeds the 280-byte core limit', 'path'
    return None


def frame_step_off(record, control, off):
    """record and publish why this device has no frame stepping (the tools quote it: frostline_frame.frame_step_off)"""
    record['frame_step_auto'] = {'on': False, 'why': off[0], 'code': off[1]}
    (control / FRAME_STEP_OFF).write_text(json.dumps(record['frame_step_auto']) + '\n')
    if off[1] == 'core-lacks-d251':   # the tools' typed refusal (frostline_frame.py CORE_UNSUPPORTED)
        (control / 'frostline-time-page.unsupported').touch()


def clock_helper():
    """a descriptor of the kit's Go helper, checked against its pin, for the page's warden; None: the warden is Python then"""
    try:
        fr = _resident_module()
        return None if fr is None else fr.verified_fd(fr.binary())
    except Exception as error:   # noqa: BLE001 - never a reason for a device without a warden
        print('clock warden: Python (%r)' % (error,), file=sys.stderr, flush=True)
        return None


def frame_step_open(make_page, control, step, grid_off=False, screens=None):
    """the time page and, with STEP, the frame-step control page and its warden: all of them or none"""
    page = make_page()
    if not step:
        return page
    try:
        page.open_step_control(grid_off=grid_off)
        # review of #1284: a dead runner never leaves the device frozen (finding 2: the warden on the page's owner lock), and a
        # frame is read only at the device's own size (finding 1)
        helper = clock_helper()
        try:
            page.start_warden(control, helper)
        finally:
            if helper is not None:
                os.close(helper)
        page.screens = screens
    except BaseException:
        page.close()
        raise
    return page


def frame_step_error(error):
    """a setup failure as a sentence without host paths (members read it)"""
    detail = getattr(error, 'strerror', None)
    return 'its frame-step pieces could not be set up (%s%s)' % (type(error).__name__, ': ' + detail if detail else '')


def frame_step_prepare(args, record, control, make_page, grid_off, screens, asked_live):
    """-> the live TimePage. With --frame-step-auto a failure leaves a plain device that says why (None), unless the launch
    itself asked for a live time page (ASKED_LIVE: then that page alone, and its failure is the launch's, as before). The
    strict framestep variant fails. Runs before any guest process starts, so nothing has read the environment yet."""
    auto = (record.get('frame_step_auto') or {}).get('on') is True
    step = bool(getattr(args, 'frame_step_ready', False))
    try:
        page = frame_step_open(make_page, control, step, grid_off, screens)
    except Exception as error:   # noqa: BLE001 - in auto mode any failure means a plain device, not a failed `up`
        if not auto:
            raise
        print('frame stepping off: %r' % (error,), file=sys.stderr, flush=True)
        args.frame_step_ready, args.time_scale_live = False, asked_live
        frame_step_off(record, control, (frame_step_error(error), 'setup'))
        return make_page() if asked_live else None
    if step:
        (control / FRAME_STEP_ON).write_text(json.dumps({'on': True}) + '\n')
    return page


def frame_step_drop(args, env, record, control, why):
    """back to a plain device before its first process: close the page (its warden ends), clear every time and step variable"""
    page = TIME_PAGE.pop('page', None)
    if page is not None:
        page.close()
    reset_device_time_env(env)
    for key in ('FROSTLINE_FRAME_STEP', 'FROSTLINE_FRAME_STEP_SAMPLE_TIMEOUT', 'FROSTLINE_FRAME_STEP_SYNC_BOUND'):
        env.pop(key, None)
        os.environ.pop(key, None)
    for key in ('time_scale', 'frame_step_ready', 'frame_step_control', 'frame_step_sample_timeout', 'frame_step_sync_bound_ms'):
        record.pop(key, None)
    args.time_scale_live = args.frame_step_ready = False
    (control / FRAME_STEP_ON).unlink(missing_ok=True)
    frame_step_off(record, control, (why, 'setup'))


class StartedServer:
    """an already entered darlingserver as a context manager (its __exit__ still records how it ended)"""
    def __init__(self, server):
        self.server = server

    def __enter__(self):
        return self.server

    def __exit__(self, *exc):
        return self.server.__exit__(*exc)


def frame_step_exited_70(pid, settle_s, mapped=None):
    """did PID exit 70 within SETTLE_S? WNOWAIT: the exit stays for its Popen and server_watch, which report any other death.
    MAPPED(PID) true ends the wait early: the server exits 70 only when it cannot map the page (D251), at once. Waiting the
    whole SETTLE_S made every `up` 0.25 s slower (MEASURED lab 5, 11-30, SpaceQuest, n=16 per arm: 6.64 s against 6.39 s)."""
    deadline = time.monotonic() + settle_s
    done = False
    while True:
        info = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT | os.WNOHANG)
        if info is not None:
            return info.si_code == os.CLD_EXITED and info.si_status == 70
        if done or time.monotonic() >= deadline:
            return False
        if mapped is not None and mapped(pid):
            done = True   # one more look: a page of the wrong layout is refused right after the mapping
        time.sleep(0.005)


FROZEN_SERVER_LOG_OPEN = 'open(os.path.join(self.exec_dir, "server.log"), "xb")'


def guest_server_patch(h, anchor, nofile_soft):
    """the harness Server H as the runner starts it: darlingserver's soft RLIMIT_NOFILE (NOFILE_SOFT None: inherited) and a guarded start:
    a tree kit's harness (the tree's arm-hello) makes server.log O_EXCL|O_NOFOLLOW by the folder fd and keeps its start; the lab route's
    frozen copy opens it by path, so its start becomes guest_server_enter below ANCHOR. A start of neither shape is refused loudly."""
    import inspect
    if getattr(h.Server.__enter__, 'guest_guarded', False):
        return
    src = inspect.getsource(h.Server.__enter__)
    tree = 'os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC' in src and 'dir_fd=' in src
    if not (tree or FROZEN_SERVER_LOG_OPEN in src) or not hasattr(h, 'SOCKET') or not hasattr(h, 'Refused'):
        raise RuntimeError('the harness Server start changed: if the frozen copy now makes server.log through a guarded create, delete guest_server_enter and this patch in the same change')
    if nofile_soft is not None:
        def nofile_server_init(self, exec_dir, build, prefix, _init=h.Server.__init__):
            _init(self, exec_dir, build, prefix)
            self.argv = darlingserver_nofile_argv(self.argv, nofile_soft)
        h.Server.__init__ = nofile_server_init
    h.Server.__enter__ = enter = h.Server.__enter__ if tree else (lambda self: guest_server_enter(self, anchor, h))
    enter.guest_guarded = True


def harness_ready(h, run, limits, nofile_soft):
    """what a run puts on the harness it has loaded before it starts a darlingserver: LIMITS, this launch's, in place of the harness's own, and the
    guarded start. A runner that comes back from the Go worker has loaded the harness anew and does it again: without the first a phone that starts a
    server of its own for each generation (one without a device host) ended at its first relaunch after a rest ('prlimit' is not in list)."""
    h.limits = lambda: list(limits)
    guest_server_patch(h, run, nofile_soft)


def guarded_server(h, exec_dir, build, prefix):
    """a new harness Server for EXEC_DIR, only once guest_server_patch has put its guarded start on it (else RuntimeError)"""
    if not getattr(h.Server.__enter__, 'guest_guarded', False):
        raise RuntimeError('the harness Server is not patched (guest_server_patch): its start would open server.log by path')
    return h.Server(str(exec_dir), build, prefix)


def guest_server_enter(server, anchor, h):
    """the harness Server's __enter__ (the lab route's frozen arm-hello copy's), its server.log made by guest_log (O_EXCL, by the folder
    fd below the write root ANCHOR) instead of opened by path; a name already there is renamed aside first, never opened. Once the frozen
    copy makes server.log through a guarded create itself, this function and guest_server_patch's frozen shape are deleted then."""
    log = Path(server.exec_dir) / 'server.log'
    with contextlib.suppress(FileNotFoundError), guest_parent(anchor, log) as (d, name):   # a name the guest left (server-gN/): moved aside
        os.rename(name, '%s.guest-%s' % (name, secrets.token_hex(4)), src_dir_fd=d, dst_dir_fd=d)
    server.log = guest_log(anchor, log, fresh=True)
    server.proc = subprocess.Popen(server.argv, stdin=subprocess.DEVNULL, stdout=server.log, stderr=subprocess.STDOUT, start_new_session=True)
    deadline = time.monotonic() + 15
    while not os.path.exists(os.path.join(server.prefix, h.SOCKET)):
        if server.proc.poll() is not None or time.monotonic() > deadline:
            server.stop()
            raise h.Refused('darlingserver did not create its socket (exit %s)' % server.proc.returncode)
        time.sleep(0.002)
    return server


def frame_step_server(make, log_dir, prefix, h, drop, settle_s=0.2):
    """the context manager of one darlingserver: MAKE()'s own, unentered, unless DROP can turn this device plain"""
    if drop is None:
        return make()
    return StartedServer(frame_step_start_server(make, log_dir, os.path.join(prefix, h.SOCKET), drop, settle_s))


def frame_step_start_server(make, log_dir, socket_path, drop, settle_s=0.2):
    """-> an entered darlingserver. It maps the live time page itself and exits 70 when it cannot (D251). DROP (only for the
    first server of a device whose page --frame-step-auto added) turns the device into a plain one; the server then starts
    again. The exit can come just after the socket, so the start waits SETTLE_S for it."""
    server = make()
    try:
        server.__enter__()
    except Exception:
        if getattr(server.proc, 'returncode', None) != 70:
            raise
    else:
        page = TIME_PAGE.get('page')
        if not frame_step_exited_70(server.proc.pid, settle_s, None if page is None else page.mapped_by):
            return server
        server.stop()
    drop()
    log = Path(log_dir) / 'server.log'
    if log.exists():
        os.replace(log, log.with_name('server.log.frame-step-setup'))   # the server opens its log exclusively
    Path(socket_path).unlink(missing_ok=True)   # a stale socket would pass for the new server's
    server = make()
    server.__enter__()
    return server


class TimePage:
    """lab 3 v152/v153 (live time scale, D251): the device's time page, layout 2 (fl_time_page.h in the core; the host race
    test compiles that header against this writer). A 4 KiB file every device process maps read-only (libsystem_kernel
    clock_gettime.c, darlingserver rtclock_arm64.c); little-endian 64-bit words:
        seq, magic, pend_mono, pend_real, slice_ns, slot[2], boot = {n, h_mono, a_mono, h_real, a_real}
    The segment in force is slot[seq & 1]: device time = a + (min(t, pend) - h) / n (clamped at a).
    A switch (one pwrite per step, each its own system call, ordered by the kernel's write path):
      1. pend = -1 (pending, no time yet): readers that see it wait (a short spin, then sleeps) until the cap is written;
         then pend = now, read only after step 1 is visible, so it is later than every reading taken before; from here
         readers cap their host reading at pend (review of #916, finding 1: a time read before its write is visible let
         readers step back, as did reading H first);
      2. H = now (>= pend); the new slot starts at the old mapping's value at H, so MONOTONIC is continuous;
      3. write the inactive slot, then seq + 1 (the new slot is in force);
      4. pend = 0, in a finally: a write that fails or raises midway still releases the readers (finding 2). A writer
         killed between 1 and 4 leaves the device's clocks at the cap or each reader's last good value.
    The WALL clock (REALTIME) is not stepped by default. MEASURED lab 3 v153: Darwin's libc computes CLOCK_MONOTONIC as
    the wall clock minus a boot time it does not re-read (XNU moves the boot time when the clock is set; Darling does
    not), so bringing the wall clock forward on a switch to 1 made the app's CLOCK_MONOTONIC jump forward by the same
    28.3 s while Mach time stayed continuous. `"wall_step": true` in a request still does it, for that experiment only;
    catching the wall clock up by a slew instead is proposed to root (review of #916, finding 7).
    Requests: CONTROL/frostline-time-scale-<name>.req = {"n": 1..64, "id": ...}; reply CONTROL/frostline-time-scale-<id>.json
    (written atomically) once one slice has passed, so every sliced wait has re-read the page. Every segment is kept.
    slice_ns is the longest a finite wait of a device process sleeps before it reads the page again: REST_NS while nobody
    touches a clock at real time (100 ms slices were most of an idle device's wakeups), the step slice (`slice`) before an
    advance of a held clock or a switch, after the longer sleeps have woken (_arm). poll() rests it again.
    CONTROL is the run's host-owned control folder R/control/<run>/ (run_folders_check), never the guest-writable RUN: every
    time-scale and frame-step request, command, status, reply, step log and frame lives there, so a device can neither drive
    nor forge results about any device, itself included (root ruling 2026-11-22, DESIGN-agent-experience.md amendment)."""
    MAGIC, OFF_SEQ, OFF_PEND, OFF_SLICE, OFF_SLOT, OFF_BOOT = 0x3247415053544632, 0, 16, 32, 40, 120
    REST_NS = 1_000_000_000   # fl_time_page.h clamps to this; not less: a 1 s timeout would take two slices
    ARM_MARGIN_S, REST_AFTER_S = 0.01, 5.0   # past a 1 s wait's 5 ms timer slack; loaded, 0.44 % wake later (<= 40 ms)

    @staticmethod
    def require_guard(enabled, guard):
        if not enabled or not guard.is_file():
            raise SystemExit('a live or pinned time page requires the Landlock guest launcher')

    def __init__(self, path, n, h_mono, h_real, slice_ns=100000000, *, a_real=None, core_supports_live_time=None):
        """a_real: the device's wall clock at h_real, when it is not the host's (--start-date). Both slots get it: the boot slot is
        what the device reads its boot time from, and libc's CLOCK_MONOTONIC is the wall clock less that."""
        self.core_supports_live_time = core_supports_live_time
        self.path, self.n, self.slice = Path(path), int(n), int(slice_ns)
        self.hm = self.am = int(h_mono)
        self.hr, self.ar = int(h_real), int(h_real if a_real is None else a_real)
        self.seq = 0
        # the slice the page asks for; when the step slice last replaced the rest slice; when the clock was last touched
        self.page_slice = self.REST_NS if self.n == 1 else self.slice
        self.armed_at = self.touched_at = float('-inf')
        # review of #1136 (P1 3): every clock and frame-step control write takes this lock and names its owner, so a take
        # worker that outlived its generation (abandoned in finish) can never move the clock of the next one or a closed page
        self.lock = threading.RLock()
        self.ctl_mm = self.ctl_path = self._libc = None
        self.ctl_base = 0
        # review of #1284 (finding 3): the clock as the page says it, checked by reading it back after every write: 'live', 'held',
        # or 'unknown' (a write failed and putting the page back to live time could not be verified either); never optimistic
        self.state, self.live_n, self.state_why, self.note_dir = 'live', self.n, None, None
        # finding 2: the owner lock sits on its own read-only open (never handed to a child), so it goes exactly when this process
        # does; the warden (start_warden) waits on it and gives a held clock and a parked display back
        self.lock_fd = self.ctl_fd = self.warden = None
        self.saved_bytes = 0   # finding 1: frame PNG bytes this device's takes have written (SAVE_DEVICE_MAX)
        self.freeze_frames = []   # (folder, take): the frames interactive freezes saved, until drop_freeze_frames
        self.screens = None   # finding 1: the frame sizes this device presents [(w, h), ...] (the runner sets them; None: unknown)
        # a take signals this once its reply is set, and the runner's loop sleeps on it beside the control folder: the take's last
        # status woke the loop before the reply was set, and it then slept up to 5 s (`frame resume`, 6 of 40, MEASURED lab 5 12-01)
        self.take_wake = None
        directory = self._directory()
        try:
            # held for the runner's life: the page has a live owner. Its own open file (review of #1284, finding 2): the writable
            # one may be lent to the warden, and a lock on it would then outlive this process
            self.lock_fd, self.fd = self._open_made(directory, self.path.name, 4096, lock=True)
        finally:
            os.close(directory)
        try:
            page = bytearray(4096)
            struct.pack_into('<Q4q', page, 0, 0, self.MAGIC, 0, 0, self.page_slice)
            for offset in (self.OFF_SLOT, self.OFF_BOOT):
                struct.pack_into('<5q', page, offset, self.n, self.hm, self.am, self.hr, self.ar)
            if os.pwrite(self.fd, page, 0) != len(page):
                raise OSError('short write initializing the time page')
            os.fchmod(self.fd, 0o444)
            self.take_wake = os.eventfd(0, os.EFD_NONBLOCK | os.EFD_CLOEXEC)
        except BaseException:
            self.close()
            raise
        self.segments = [self._seg(0.0)]
        # lab tests only: pause the writer after step 1 (readers sleep-wait) or after the cap (readers run, time stands).
        # Re-read of #916 (hardening): the runner's own environment only, never fl_switch, so FROSTLINE_CHILD_ENV_* (which a
        # caller of an installed launch controls and which crosses sudo) cannot freeze the device's clocks at every switch;
        # an installed runner's environment is the unit's, so the hooks exist on lab routes alone
        try:
            self.stall_s = float(os.environ.get('FROSTLINE_TIME_PAGE_TEST_STALL_S') or 0)
            self.stall_at = int(os.environ.get('FROSTLINE_TIME_PAGE_TEST_STALL_AT') or 2)
        except ValueError:
            self.stall_s, self.stall_at = 0.0, 2

    def _directory(self):
        """the time-page directory launch.py made (prepare_run): a real directory of this user with mode 0700"""
        try:
            directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError as error:
            raise RuntimeError(f'the time-page directory must be a real directory: {self.path.parent}: {error}') from error
        st = os.fstat(directory)
        if st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != 0o700:
            os.close(directory)
            raise RuntimeError(f'the time-page directory must be owned by the runner, mode 0700: {self.path.parent}')
        return directory

    @staticmethod
    def _open_made(directory, name, size, lock=False):
        """NAME in DIRECTORY as launch.py made it before the device's tree started (prepare_run: empty) or as this runner left
        it (SIZE bytes, its lock free): a regular file of this user with one link. Never created here. -> (read-only descriptor,
        LOCKed exclusively when asked, writable descriptor), both of that one file"""
        try:
            ro = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=directory)
        except OSError as error:
            raise RuntimeError(f'the time page {name} (launch.py makes it) cannot be opened: {error.strerror}') from error
        try:
            st = os.fstat(ro)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_nlink != 1 or st.st_size not in (0, size):
                raise RuntimeError(f'{name} is not a time page launch.py made')
            if lock:
                try:
                    fcntl.flock(ro, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as error:
                    raise RuntimeError(f'the time page {name} is in use') from error
            os.fchmod(ro, 0o600)   # a page this runner filled before is read-only (0444)
            rw = os.open(name, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory)
            now = os.fstat(rw)
            if (now.st_dev, now.st_ino) != (st.st_dev, st.st_ino):
                os.close(rw)
                raise RuntimeError(f'the time page {name} changed while it was opened')
        except BaseException:
            os.close(ro)
            raise
        return ro, rw

    def _seg(self, took_ms):
        return {'n': self.n, 'host_mono_ns': self.hm, 'app_mono_ns': self.am, 'host_real_ns': self.hr, 'app_real_ns': self.ar,
                'took_ms': took_ms}

    def drop_freeze_frames(self):
        """delete the frame PNGs earlier freezes saved in CONTROL (gc never measures that folder, and every member's devices share
        its disk). Their client copied each step's frames when the step answered, so one freeze's frames at most stay: until
        the next freeze, the end of the launch generation or, after a `down`, the next launch (launch.py prepare_run).
        A take's folder is not listed: `take` copies it after the take."""
        for path, take in self.freeze_frames:
            shutil.rmtree(path, ignore_errors=True)
            self.saved_bytes -= take.saved_take
        self.freeze_frames = []

    # A parked runner (runner_park) comes back as a new Python process in the same PID: the page's files, its owner lock and its
    # warden stay, its Python side goes over as data. An attribute is on one of these lists (test_runner_park_state).
    PARK_KEEPS = ('core_supports_live_time', 'path', 'n', 'slice', 'hm', 'am', 'hr', 'ar', 'seq', 'held', 'page_slice', 'armed_at',
                  'touched_at', 'state', 'live_n', 'state_why', 'note_dir', 'lock_fd', 'fd', 'ctl_fd', 'take_wake', 'ctl_path',
                  'warden', 'saved_bytes', 'freeze_frames', 'screens', 'segments', 'stall_s', 'stall_at')
    PARK_REMAKES = ('lock', 'ctl_mm', 'ctl_base', '_libc', 'take', 'mapped', 'verified', 'pending', 'other_users')   # the last four: each look's own

    def __getstate__(self):
        return dict({k: getattr(self, k) for k in self.PARK_KEEPS}, launch_helpers=dict(self.LAUNCH_HELPERS),
                    freeze_frames=[(path, take.saved_take) for path, take in self.freeze_frames])

    def __setstate__(self, state):
        self.LAUNCH_HELPERS.update(state.pop('launch_helpers'))
        vars(self).update(state, lock=threading.RLock(), ctl_mm=None, ctl_base=0, _libc=None,
                          freeze_frames=[(path, argparse.Namespace(saved_take=n)) for path, n in state['freeze_frames']])
        for fd in self.park_fds():
            os.set_inheritable(fd, False)
        if self.ctl_fd is not None:
            self._map_step_control()
        try:   # nobody else writes the page: it reads as it was left. If not, poll() puts the clock back to live time, verified
            self._verify(self.seq, (0, 0), (self.n, self.hm, self.am, self.hr, self.ar))
        except OSError as error:
            self._set_state('unknown', str(error))

    def park_fds(self):
        """the files that keep the page alive: the owner lock (its loss wakes the warden), the page, the control page, the take's signal"""
        return [fd for fd in (self.lock_fd, self.fd, self.ctl_fd, self.take_wake) if fd is not None]

    def park_busy(self):
        """whether this page needs its runner now: a take, a clock that is held or not known or not back at rest slices, or a request
        less than PARK_QUIET_S ago"""
        return (self.take is not None or self.fd is None or self.state != 'live' or self.n == 1 and self.page_slice != self.REST_NS
                or time.monotonic() - self.touched_at < PARK_QUIET_S)

    def take_ready(self):
        """called by a take's thread once its reply is set: poll() has something to write"""
        with self.lock:
            if self.take_wake is not None:
                os.eventfd_write(self.take_wake, 1)

    def wake_fds(self):
        """what the runner's loop waits on for this page, beside the control folder"""
        return [] if self.take_wake is None else [self.take_wake]

    def close(self):
        with self.lock:
            if self.take_wake is not None:
                os.close(self.take_wake)
                self.take_wake = None
            if self.ctl_mm is not None:
                try:
                    self.ctl_mm.close()
                except BufferError:   # a ctypes view still open: leave the mapping to the process exit, drop the file
                    pass
                self.ctl_mm = None
            if self.ctl_fd is not None:
                os.close(self.ctl_fd)
                self.ctl_fd = None
            if self.fd is not None:   # the page stays: launch.py removes it once the run ended (sweep_time_pages)
                os.close(self.fd)
                self.fd = None
            if self.lock_fd is not None:   # last: a warden wakes, finds nothing held and exits
                os.close(self.lock_fd)
                self.lock_fd = None
            if self.warden is not None:
                try:
                    self.warden.wait(5)
                except Exception:
                    pass

    # -- review of #1284 (finding 2): a runner that dies never leaves the device frozen --
    WARDEN = r'''
        import fcntl, json, os, struct, sys, time
        page, ctl, wait, note = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
        fcntl.flock(wait, fcntl.LOCK_EX)   # returns once the runner's own lock is gone: its exit, SIGKILL, the OOM killer, or its close()
        out = {}
        def pw(fd, data, off):
            if os.pwrite(fd, data, off) != len(data):
                raise OSError('short write')
        try:
            b = os.pread(page, 160, 0)
            seq, magic, pm, pr = struct.unpack_from('<Q3q', b, 0)
            if magic == 0x3247415053544632 and (pm or pr):   # pending or held: live from where the readers are, at the live scale
                n, hm, am, hr, ar = struct.unpack_from('<5q', b, 40 + 40 * (seq & 1))
                ln = struct.unpack('<I', os.pread(ctl, 4, 40))[0] if ctl >= 0 else 0
                ln = ln if 1 <= ln <= 1000 else max(1, min(n, 1000))
                tm, tr = time.clock_gettime_ns(time.CLOCK_MONOTONIC), time.clock_gettime_ns(time.CLOCK_REALTIME)
                vm = am + max(0, (min(tm, pm) if pm > 0 else tm) - hm) // max(1, n)
                vr = ar + max(0, (min(tr, pr) if pr > 0 else tr) - hr) // max(1, n)
                pw(page, struct.pack('<2q', -1, -1), 16)
                pw(page, struct.pack('<5q', ln, tm, vm, tr, vr), 40 + 40 * ((seq + 1) & 1))
                pw(page, struct.pack('<Q', seq + 1), 0)
                pw(page, struct.pack('<2q', 0, 0), 16)
                out.update(clock='live', n=ln, held_ns=vm)
            if ctl >= 0 and struct.unpack('<I', os.pread(ctl, 4, 12))[0]:   # a take was on: hand DisplayHost's parked link and the gate back
                for off, fmt, v in ((12, '<I', 0), (16, '<I', 0), (24, '<Q', 0)):
                    pw(ctl, struct.pack(fmt, v), off)
                for off in (32, 8):   # gate_seq, then req: DisplayHost's step thread re-reads req within 1 s, sees take 0 and releases
                    pw(ctl, struct.pack('<I', (struct.unpack('<I', os.pread(ctl, 4, off))[0] + 1) & 0xffffffff), off)
                out['display'] = 'released'
        except Exception as error:
            out['error'] = repr(error)[:200]
        if out and note:
            try:
                d = os.open(note, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                f = os.open('frostline-time-page.warden.json', os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600, dir_fd=d)
                os.write(f, json.dumps(dict(out, runner='gone', t_ns=time.clock_gettime_ns(time.CLOCK_REALTIME))).encode())
                os.close(f)
                os.close(d)
            except OSError:
                pass
        '''

    def start_warden(self, note_dir=None, helper=None):
        """review of #1284 (finding 2): a small host process (its own session, so a group kill of the runner spares it) that blocks
        on the page's owner lock. When the runner is gone (the lock is the liveness signal: the kernel drops it however the runner
        ends) it puts a held or pending clock back to live time at the live scale and hands DisplayHost's parked link and the input
        gate back, then notes it in CONTROL/frostline-time-page.warden.json. On a normal end it finds nothing held and exits.
        HELPER: a descriptor of the kit's checked Go helper (clock_helper), which does all of this itself in a third of the memory
        (clockhold.go) and waits before its runtime starts (rest.go); None: Python does. Whichever waits also writes: a program that
        had to start first would leave the phone standing still for that long."""
        import subprocess
        import sys
        import textwrap
        with self.lock:
            if self.warden is not None or self.fd is None:
                return self.warden
            wait = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
            ctl = -1 if self.ctl_fd is None else self.ctl_fd
            fds = [x for x in (self.fd, ctl, wait) if x >= 0]
            own = [str(self.fd), str(ctl), str(wait), str(note_dir or '')]
            ways = [[sys.executable, '-I', '-S', '-c', textwrap.dedent(self.WARDEN)]]
            if helper is not None:
                ways.insert(0, [f'/proc/self/fd/{helper}', '@r%018xl%08x' % (0, wait), 'clock-hold'])
            try:
                for way in ways:
                    try:
                        self.warden = subprocess.Popen([*way, *own], pass_fds=(*fds, helper) if way is not ways[-1] else tuple(fds),
                                                       close_fds=True, start_new_session=True, stdin=subprocess.DEVNULL,
                                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        break
                    except OSError:   # this machine does not run it: the Python part does
                        if way is ways[-1]:
                            raise
            finally:
                os.close(wait)
            return self.warden

    # -- review of #1136 (P1 1): the frame-step CONTROL page, host-owned (genuine_ca_output.m cvstepctl) --
    CTL_MAGIC, CTL_SIZE = 0x43534c46, 4096
    CTL_REQ, CTL_TAKE, CTL_SAMPLE_BOUND, CTL_FLAGS, CTL_GATE_NS, CTL_GATE_SEQ = 8, 12, 16, 20, 24, 32
    CTL_LIVE_N = 40   # review of #1284 (finding 2): the live scale to go back to (the warden's; DisplayHost never reads it)
    CTL_FLAG_GRID_OFF = 1   # FROSTLINE_GLASS_HINT_GRID=0: no process uses the glass grid, even in a take

    def open_step_control(self, grid_off=False):
        """The page every device process maps read-only at $FROSTLINE_TIME_PAGE.step (genuine_ca_output.m, glass_ca.c through
        it, glass_hint.m in the app and in hosted view services, which get FROSTLINE_TIME_PAGE from libsystem_kernel's execve).
        It sits in the time page's directory (the runner's, outside every guest write root), so no guest can write, truncate or
        replace it, and this process may map it: its size changes only here. The runner's half of the futex words."""
        with self.lock:
            directory = self._directory()
            try:
                ro, fd = self._open_made(directory, self.path.name + '.step', self.CTL_SIZE)
                os.close(ro)
            finally:
                os.close(directory)
            try:
                page = bytearray(self.CTL_SIZE)
                struct.pack_into('<II', page, 0, self.CTL_MAGIC, 1)
                struct.pack_into('<I', page, self.CTL_FLAGS, self.CTL_FLAG_GRID_OFF if grid_off else 0)
                struct.pack_into('<I', page, self.CTL_LIVE_N, self.live_n)
                if os.pwrite(fd, page, 0) != len(page):
                    raise OSError('short write initializing the frame-step control page')
                os.fchmod(fd, 0o444)
                self.ctl_fd = fd   # review of #1284 (finding 2): kept (close-on-exec) for the warden, and for a runner that parks
                self._map_step_control()
            except BaseException:   # review of #1224 (non-blocking): a page that failed to initialise holds nothing
                self.ctl_fd = None
                os.close(fd)
                raise
            self.ctl_path = self.path.parent / (self.path.name + '.step')
            return self.ctl_path

    def _map_step_control(self):
        import mmap
        self.ctl_mm = mmap.mmap(self.ctl_fd, self.CTL_SIZE, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE)
        self.ctl_base = ctypes.addressof(ctypes.c_char.from_buffer(self.ctl_mm))

    def _owned(self, owner):
        if owner is not None and getattr(owner, 'abandoned', False):
            raise FrameStep.Cancelled('this take was abandoned when its launch generation ended; it no longer owns the clocks')
        if self.fd is None:
            raise RuntimeError('the time page is closed')

    def ctl_get(self, off, fmt='<I'):
        with self.lock:
            if self.ctl_mm is None:
                raise RuntimeError('no frame-step control page')
            return struct.unpack_from(fmt, self.ctl_mm, off)[0]

    def ctl_put(self, owner, off, value, fmt='<I', wake=False):
        """one control word (and a futex wake on it), by the take that owns the page"""
        with self.lock:
            self._owned(owner)
            if self.ctl_mm is None:
                raise RuntimeError('no frame-step control page')
            struct.pack_into(fmt, self.ctl_mm, off, value)
            if wake:   # FUTEX_WAKE (shared: DisplayHost waits on its read-only mapping of the same page)
                if self._libc is None:
                    self._libc = ctypes.CDLL(None, use_errno=True)
                    self._libc.syscall.restype = ctypes.c_long
                self._libc.syscall(ctypes.c_long(98 if platform.machine() in ('aarch64', 'arm64') else 202), ctypes.c_void_p(self.ctl_base + off),
                                   ctypes.c_long(1), ctypes.c_long(0x7fffffff), ctypes.c_long(0), ctypes.c_long(0), ctypes.c_long(0))

    held = False   # lab 3 v180: a frame-step take holds the device at self.am (see hold)

    def app(self, h_mono):
        if self.held:
            return self.am
        return self.am + (max(0, h_mono - self.hm) // self.n)

    def _app_real(self, h_real):
        return self.ar if self.held else self.ar + (max(0, h_real - self.hr) // self.n)

    def _pw(self, data, off):
        """review of #1284 (finding 3): one checked write; a short write is an error, never half a record"""
        if os.pwrite(self.fd, data, off) != len(data):
            raise OSError('short write to the time page at byte %d' % off)

    def _read_back(self):
        b = os.pread(self.fd, 160, 0)
        seq, _magic, pm, pr = struct.unpack_from('<Q3q', b, 0)
        return seq, pm, pr, struct.unpack_from('<5q', b, self.OFF_SLOT + 40 * (seq & 1))

    def _verify(self, seq, cap, slot):
        got = self._read_back()
        if got != (seq, cap[0], cap[1], tuple(slot)):
            raise OSError('the time page does not read back what was written (seq %d, pend %d)' % (got[0], got[1]))

    def _committed(self, seq, slot, held):
        """Python's state, changed only after the page read back the same (finding 3: they never disagree)"""
        self.seq = seq
        self.n, self.hm, self.am, self.hr, self.ar = slot
        self.held = held
        self.touched_at = time.monotonic()
        if not held:
            self.live_n = self.n
            if self.ctl_mm is not None:
                struct.pack_into('<I', self.ctl_mm, self.CTL_LIVE_N, self.live_n)
        self._set_state('held' if held else 'live')

    def _set_state(self, state, why=None):
        changed = (state, why) != (self.state, self.state_why)
        self.state, self.state_why = state, why
        # state transitions (one for a whole freeze or take, never one per step), and every live commit (a switch, the end of a
        # take or freeze). While held, app_mono_ns is where the device clock stands. Live frame step: the segment goes with it, so host tools map a host reading onto the device clock (frostline_frame
        # device_segment): after a freeze the device runs behind the host by the time it was held, which no (n, epoch) form says
        if (changed or state == 'live') and self.note_dir is not None:
            try:
                tmp = self.note_dir / '.frostline-time-page.state.tmp'
                tmp.write_text(json.dumps({'clock': state, 'why': why, 'n': self.n, 't_ns': time.clock_gettime_ns(time.CLOCK_REALTIME),
                                           'seq': self.seq, 'host_mono_ns': self.hm, 'app_mono_ns': self.am}))
                os.replace(tmp, self.note_dir / 'frostline-time-page.state.json')
            except OSError:
                pass

    def _recover(self, error):
        """review of #1284 (finding 3): a clock write failed midway. Put the page back to live time (the live scale) from the last
        committed value, which no reader has passed (a pending cap makes readers wait and then keep their last value), check that it
        reads back, and only then say live. If that fails too the clock is 'unknown', never 'live'. Always raises the first error."""
        try:
            seq = self._read_back()[0] + 1
            tm, tr = time.clock_gettime_ns(time.CLOCK_MONOTONIC), time.clock_gettime_ns(time.CLOCK_REALTIME)
            slot = (self.live_n, tm, self.app(tm), tr, self._app_real(tr))
            self._pw(struct.pack('<2q', -1, -1), self.OFF_PEND)
            self._pw(struct.pack('<5q', *slot), self.OFF_SLOT + 40 * (seq & 1))
            self._pw(struct.pack('<Q', seq), self.OFF_SEQ)
            self._pw(struct.pack('<2q', 0, 0), self.OFF_PEND)
            self._verify(seq, (0, 0), slot)
        except Exception as again:
            self._set_state('unknown', 'a clock write failed (%s) and the way back to live time failed too (%s)' % (
                str(error)[:120], str(again)[:120]))
            raise OSError('time page write failed and the clock state is unknown: %s' % error) from error
        self._committed(seq, slot, False)
        self.state_why = 'a clock write failed (%s); the clock was put back to live time and read back' % str(error)[:160]
        raise OSError('time page write failed; the clock is live again (verified): %s' % error) from error

    def recover_unknown(self):
        """poll(): while the clock state is unknown, try to resume (live, verified) again; True once it is known"""
        with self.lock:
            if self.state != 'unknown' or self.fd is None:
                return self.state != 'unknown'
            try:
                self._recover(OSError(self.state_why or 'unknown clock state'))
            except OSError:
                pass
            return self.state != 'unknown'

    def _arm(self, wait=False):
        """ask for step slices. wait (before device time jumps or speeds up): until every wait that read the rest slice, which
        sleeps at most REST_NS from its read, has woken"""
        self.touched_at = time.monotonic()
        if self.page_slice != self.slice:
            self.page_slice = None   # a failed write is written again by the next call
            self._pw(struct.pack('<q', self.slice), self.OFF_SLICE)
            self.page_slice, self.armed_at = self.slice, time.monotonic()
        if wait:
            time.sleep(max(0.0, self.armed_at + self.REST_NS / 1e9 + self.ARM_MARGIN_S - time.monotonic()))

    def rest(self):
        """back to rest slices once the clock has run untouched at real time for REST_AFTER_S, with no take (poll)"""
        with self.lock:
            if (self.fd is not None and self.take is None and self.state == 'live' and self.n == 1 and self.page_slice != self.REST_NS
                    and time.monotonic() - self.touched_at >= self.REST_AFTER_S):
                try:
                    self.page_slice = None
                    self._pw(struct.pack('<q', self.REST_NS), self.OFF_SLICE)
                    self.page_slice = self.REST_NS
                except OSError:
                    pass   # the next arm writes the step slice; until then idle wakeups only

    def hold(self, b_mono, owner=None):
        """lab 3 v180 frame step (DESIGN-lab3-frame-step.md): every device clock reads exactly b_mono from now on (REALTIME
        moves by the same amount, so Darwin's wall-minus-boot MONOTONIC agrees), until the next hold or switch. The switch's
        writer order, but the cap stays set at the new slot's start, so device time stands still at b. b never goes back."""
        with self.lock:
            self._owned(owner)
            return self._hold(b_mono)

    def _hold(self, b_mono):
        self._arm(wait=self.held and int(b_mono) > self.am)   # an advance of a held clock jumps; holding a live one does not
        hm, hr = time.clock_gettime_ns(time.CLOCK_MONOTONIC), time.clock_gettime_ns(time.CLOCK_REALTIME)
        cur_m = self.app(hm)
        cur_r = self._app_real(hr)
        b = max(int(b_mono), cur_m)
        slot, seq = (1, hm, b, hr, cur_r + (b - cur_m)), self.seq + 1
        try:   # review of #1284 (finding 3): every write checked and the page read back before Python says held
            self._pw(struct.pack('<2q', -1, -1), self.OFF_PEND)                                   # readers wait
            self._pw(struct.pack('<5q', *slot), self.OFF_SLOT + 40 * (seq & 1))
            self._pw(struct.pack('<Q', seq), self.OFF_SEQ)
            self._pw(struct.pack('<2q', hm, hr), self.OFF_PEND)   # the cap at the slot's start: device time = b exactly
            self._verify(seq, (hm, hr), slot)
        except Exception as error:
            self._recover(error)
        self._committed(seq, slot, True)
        return b

    def switch(self, n2, wall_step=False, owner=None):
        with self.lock:
            self._owned(owner)
            return self._switch(n2, wall_step)

    def _switch(self, n2, wall_step=False):
        self._arm(wait=True)
        t0 = time.monotonic()
        prev, stepped = self.n, None
        try:   # review of #1284 (finding 3): checked writes, read back; a failure goes back to live time (verified) or 'unknown'
            self._pw(struct.pack('<2q', -1, -1), self.OFF_PEND)                                   # 1 pending
            if self.stall_s and self.stall_at == 1:
                time.sleep(self.stall_s)
            pm, pr = time.clock_gettime_ns(time.CLOCK_MONOTONIC), time.clock_gettime_ns(time.CLOCK_REALTIME)
            self._pw(struct.pack('<2q', pm, pr), self.OFF_PEND)                                   # the cap
            if self.stall_s and self.stall_at == 2:
                time.sleep(self.stall_s)
            hm, hr = time.clock_gettime_ns(time.CLOCK_MONOTONIC), time.clock_gettime_ns(time.CLOCK_REALTIME)   # 2
            am, ar = self.app(hm), self._app_real(hr)   # v180: from a hold, its value
            if int(n2) == 1 and wall_step and hr > ar:
                stepped, ar = round((hr - ar) / 1e6, 3), hr   # the wall clock forward to host real time
            slot, seq = (int(n2), hm, am, hr, ar), self.seq + 1
            self._pw(struct.pack('<5q', *slot), self.OFF_SLOT + 40 * (seq & 1))                   # 3
            self._pw(struct.pack('<Q', seq), self.OFF_SEQ)
            self._pw(struct.pack('<2q', 0, 0), self.OFF_PEND)                                     # 4
            self._verify(seq, (0, 0), slot)
        except Exception as error:
            self._recover(error)
        self._committed(seq, slot, False)
        seg = self._seg(round((time.monotonic() - t0) * 1000, 3))
        seg['previous'] = prev
        if stepped is not None:
            seg['wall_stepped_ms'] = stepped
        self.segments.append(seg)
        return seg

    DEVICE_EXES = ('mldr', 'darlingserver')

    def _page_id(self):
        st = os.fstat(self.fd)
        return st.st_ino, '%02x:%02x' % (os.major(st.st_dev), os.minor(st.st_dev))

    def maps_page(self, maps, ident=None):
        """review of #1284 (finding 7): this page by inode and path in a maps text, never a substring: an old page's inode (a
        restart, '(deleted)') or a path inside another name does not count"""
        ino, _dev = ident or self._page_id()
        me = str(self.path)
        for line in maps.splitlines():
            f = line.split(None, 5)
            if len(f) == 6 and f[5] == me and f[4] == str(ino):
                return True
        return False

    def members(self, proc='/proc', pids=None):
        """(device pids with their start time, None) or (None, why) when membership cannot be known (fail closed)"""
        proc = Path(proc)
        if pids is None:   # re-read of #916 (hardening): a device process reparented to init is still in this launch's unit
            unit = self.unit_pids()
            if unit is None:
                return None, 'the launch unit\'s process list could not be read'
            pids = list(dict.fromkeys(descendants(os.getpid()) + unit))
        out = {}
        for pid in pids:
            try:
                stat_ = (proc / str(pid) / 'stat').read_text().rsplit(')', 1)[1].split()
            except (OSError, IndexError):
                continue   # gone
            if stat_[0] in ('Z', 'X'):
                continue   # exited: maps nothing, clocks nothing
            out[pid] = stat_[19] if len(stat_) > 19 else '?'   # start time: a reused pid is a new process
        return out, None

    def unmapped(self, proc='/proc', pids=None, skip=None):
        """device processes (Darwin images and darlingserver below this runner) that have not mapped the page, or whose
        mapping this runner cannot read: a switch would leave their clocks on another scale (review of #916, finding 8), so
        it is refused while any is listed. lab 3 v161: a device process is known by its executable as the kernel reports it
        (every Darwin image runs under mldr), not by what its maps list: a guest that loads from the dyld shared cache lists
        no libsystem_kernel.dylib, and 13 of 16 were skipped that way (MEASURED k4434). A maps file that cannot be read is
        unverified, never skipped. Review of #1284 (finding 7): the page is matched by inode and path (maps_page); a process
        list that cannot be read, or one with no device process at all, is 'membership unknown' and listed (fail closed).
        skip = {pid: start} already verified (the per-step check reads only new processes). self.verified = those that map it."""
        out, proc = [], Path(proc)
        found, why = self.members(proc, pids)
        self.mapped = 0   # device processes that have the page mapped (none of them: the core has no D251 reader)
        self.verified = dict(skip or {})
        self.pending = {}   # unmapped, but their environment names this page: still starting (unmapped_settled waits for them)
        self.other_users = []   # processes of another user (the launch unit's sudo): not this device's, not checked
        if found is None:
            return ['membership unknown (%s)' % why]
        try:
            ident = self._page_id()
        except (OSError, TypeError) as e:
            return ['membership unknown (the time page: %s)' % e]
        devices = 0
        for pid, start in found.items():
            if skip and skip.get(pid) == start:
                devices += 1
                self.mapped += 1
                continue
            try:
                exe = os.readlink(proc / str(pid) / 'exe')
            except OSError as e:
                if self.other_user(proc, pid):
                    self.other_users.append(pid)
                    continue
                if self.infrastructure(proc, pid, start):
                    continue
                out.append('%d (executable unreadable: %s; not this launch\'s helper: %s)' % (pid, e.strerror, self.stat_of(proc, pid)[0]))
                continue
            name = os.path.basename(exe.removesuffix(' (deleted)'))
            if name not in self.DEVICE_EXES:
                continue
            devices += 1
            try:
                maps = (proc / str(pid) / 'maps').read_text()
            except OSError as e:
                out.append('%d %s (maps unreadable: %s)' % (pid, name, e.strerror))
                continue
            if not self.maps_page(maps, ident):
                if self.names_page(proc, pid):
                    self.pending[pid] = start
                    out.append('%d %s (starting: its environment names this page)' % (pid, name))
                else:
                    out.append('%d %s' % (pid, name))
            else:
                self.mapped += 1
                self.verified[pid] = start
        if not devices and not out:
            out.append('membership unknown (no device process found)')
        return out

    def mapped_by(self, pid, proc='/proc'):
        """does PID map this page now? False when its mappings cannot be read"""
        try:
            return self.maps_page((Path(proc) / str(pid) / 'maps').read_text(), self._page_id())
        except (OSError, TypeError):
            return False

    LAUNCH_HELPERS = {}   # pid -> start time of infrastructure THIS runner started (the DNS-SD hold)

    @classmethod
    def launch_helper(cls, pid, proc='/proc'):
        """record a process this runner started as infrastructure: since #1449 the launch unit's helpers (tree.py host, the resident
        launch-worker, dnssd-hold) are not dumpable, so this runner cannot read their /proc/PID/exe (MEASURED lab 6, 4.38.8: every
        `frame freeze` was refused, 'not-mapped: 3 device process(es)')"""
        cls.LAUNCH_HELPERS[pid] = cls.stat_of(proc, pid)[1][19]
        return pid

    @staticmethod
    def stat_of(proc, pid):
        """(name, fields after it) of /proc/PID/stat, readable for every process: fields[1] parent pid, fields[19] start time"""
        try:
            name, _, rest = (Path(proc) / str(pid) / 'stat').read_text().partition('(')[2].rpartition(')')
            return name, rest.split() + [''] * 20
        except OSError:
            return '?', [''] * 20

    def infrastructure(self, proc, pid, start):
        """whether PID, whose executable is unreadable, is no guest: a launch_helper (same start time), or a process of the unit
        that started no later than this runner. Every guest, of every generation, is forked by this runner's tree and so starts
        after it; the kernel sets a start time at fork and neither exec nor prctl changes it. Decided from /proc/PID/stat, never
        from a name or an argv a process can set. Parent pids do not decide it: on a one-person box the namespace service (root,
        its own unit) is the parent of the launch's stages, so the stand-ins that asked it (supervise, launch tree) and `tree
        host` are no ancestor of the runner (MEASURED lab 9, 4.38.10: they refused every `frame freeze`)"""
        if self.LAUNCH_HELPERS.get(pid) == start:
            return True
        mine = self.stat_of(proc, os.getpid())[1][19]
        return start.isdigit() and mine.isdigit() and int(start) <= int(mine)

    def names_page(self, proc, pid):
        """whether PID's environment hands it this page (FROSTLINE_TIME_PAGE=<path>): a process that has it but has not mapped the
        page yet is still starting (libsystem_kernel maps it at its first initialisation, before any Darwin clock read)"""
        try:
            env = (Path(proc) / str(pid) / 'environ').read_bytes()
        except OSError:
            return False
        return b'FROSTLINE_TIME_PAGE=' + os.fsencode(str(self.path)) in env.split(b'\0')

    # B9 proof (MEASURED lab 4, 11-23): a freeze sent right after `up` was refused for one `mldr` that had not mapped the page yet
    # (3 of 14 freezes, each the newest process of a device that had just started; none in freezes sent later). A process whose
    # environment names this page maps it while it starts, so a request waits up to this long for such processes; any other
    # unmapped process (no page in its environment, unreadable) is refused at once, and one still starting after the wait is too.
    PENDING_WAIT_S = 10.0   # 3 s was short with 4 devices starting at once (lab 5: fs4d, fs8e still starting after 3 s)

    def unmapped_settled(self, wait_s=None, sleep=time.sleep, clock=time.monotonic, **where):
        """unmapped(**where), re-read while every process it lists is still starting (self.pending), for up to wait_s"""
        end = clock() + (self.PENDING_WAIT_S if wait_s is None else wait_s)
        while True:
            unm = self.unmapped(**where)
            if not unm or len(self.pending or ()) != len(unm) or clock() >= end:
                return unm
            sleep(0.05)

    @staticmethod
    def other_user(proc, pid, uid=None):
        """whether the kernel says PID runs with a user id other than this runner's (/proc/PID/status Uid: real, effective, saved,
        filesystem; readable for every process). Such a process is not one of this device's: every guest and darlingserver runs as
        the service user, and a guest cannot become another (the Landlock guard sets no_new_privs; guests hold no capabilities).
        lab 5 frame-step r4 (MEASURED on the B9 candidate kit, 11-23): since canon 4.37.7.1 an installed launch unit is
        `sudo -n python3 frostline_nsguard.py tree -- frostline-resident launch-worker ... run.py`, and sudo stays as the runner's
        grandparent with uids 999 0 0 0: its executable is unreadable to the runner (EACCES), so every freeze was refused."""
        uid = os.geteuid() if uid is None else uid
        try:
            for line in (Path(proc) / str(pid) / 'status').read_text().splitlines():
                if line.startswith('Uid:'):
                    ids = [int(x) for x in line.split()[1:]]
                    return len(ids) == 4 and any(x != uid for x in ids)
        except (OSError, ValueError):
            pass
        return False

    mapped = None
    verified = None
    pending = None
    other_users = None
    CORE_LACKS = ('refused: no device process has mapped the time page: this device\'s core has no live time page reader (D251, '
                  'Darling series 0232); frame stepping and live time scale need a 4.38 core')

    CORE_UNSUPPORTED = "refused: the pinned core does not declare live-time-page (D251)"

    def unmapped_refusal(self, unm):
        """(error, code) for a request refused because device processes have not mapped the page; code core-lacks-d251 when none
        has (the core predates D251: nothing can follow the held clock), membership-unknown when the list cannot be known, else
        not-mapped"""
        if any(u.startswith('membership unknown') for u in unm):
            return ('refused: which processes belong to this device cannot be known, so a held clock cannot be promised: %s'
                    % '; '.join(u for u in unm if u.startswith('membership unknown'))), 'membership-unknown'
        if self.mapped == 0 and self.core_supports_live_time is None:
            return self.CORE_LACKS + ' (%d unmapped: %s)' % (len(unm), ', '.join(unm[:4])), 'core-lacks-d251'
        why = ('refused: %d device process(es) have not mapped the time page (their clocks would not follow): %s'
               % (len(unm), ', '.join(unm[:8])))
        if any('executable unreadable' in u for u in unm):
            why += '. An unreadable process started after this runner and is no helper it recorded, so it may be a device process: `frostline autopsy`'
        return why, 'not-mapped'

    UNIT_PREFIX = 'ios-linux-app-'   # launch.py: one installed device per systemd unit

    @classmethod
    def unit_procs(cls, cgroup_file='/proc/self/cgroup', root='/sys/fs/cgroup'):
        """The kernel's process list for this runner's own installed launch unit."""
        lines = Path(cgroup_file).read_text().splitlines()
        cg = next((line[3:] for line in lines if line.startswith('0::')), '')
        if not cg.startswith('/') or '..' in Path(cg).parts or not Path(cg).name.startswith(cls.UNIT_PREFIX):
            return None
        return Path(root + cg) / 'cgroup.procs'

    @classmethod
    def unit_pids(cls, cgroup_file='/proc/self/cgroup', root='/sys/fs/cgroup'):
        """Every PID in this launch unit. [] outside an installed unit, None when a known unit cannot be read."""
        try:
            procs = cls.unit_procs(cgroup_file, root)
        except (OSError, ValueError):
            return []
        if procs is None:
            return []
        try:
            return [int(x) for x in procs.read_text().split()]
        except (OSError, ValueError):
            return None

    def _reply(self, ctl, rid, reply):
        tmp = ctl / ('.frostline-time-scale-%s.json.tmp' % rid)
        tmp.write_text(json.dumps(reply))
        os.replace(tmp, ctl / ('frostline-time-scale-%s.json' % rid))

    take = None   # lab 3 v180: the FrameStep running now

    def _take_done(self, ctl, record, err, save):
        done, self.take = self.take, None
        self._reply(ctl, done.rid, done.reply)
        record.setdefault('time_scale', {}).setdefault('frame_steps', []).append(
            {k: done.reply.get(k) for k in FrameStep.SUMMARY_KEYS})
        record['time_scale']['segments'] = self.segments
        record['time_scale']['n'] = self.n
        try:
            err.write(('frostline-frame-step %s\n' % json.dumps({k: done.reply.get(k) for k in FrameStep.SUMMARY_KEYS})).encode())
            err.flush()
        except (OSError, ValueError):
            pass
        save()

    def finish(self, ctl, record, err, save, why='the launch ended', join_s=15.0):
        """lab 3 v185: the launch generation ended (exit, kill, timeout or an error). poll() is not called again, so a take
        that is still running, or one that ended after the last poll, gets its reply here; requests nobody took get one too.
        Every take end path writes a reply, so `frostline watch` never waits out its own timeout."""
        if self.take is not None:
            self.take.cancel(why)   # review of #1136 (P1 3): every wait of the worker ends at its next check
            self.take.join(join_s)   # alive() is false: ack reads end at the cancel, then the release (5 s + one ACK_READ_MAX_S)
            if self.take.reply is None:   # still running (stuck in a kernel wait?): answer for it; its own end is not recorded
                self.take.reply = {'ok': False, 'id': self.take.rid, 'error': 'the take did not end within %ss after %s' % (join_s, why),
                                   'launch_ended': True, 'abandoned': True, 'frame_exact': False,
                                   'inexact': ['the take worker did not end; the runner released the device for it']}
                self.take.reply.update(self._abandon(self.take))
            self.take.reply.setdefault('launch_ended', True)
            if not self.take.reply.get('ok') and 'error' not in self.take.reply:
                self.take.reply['error'] = why
            self._take_done(ctl, record, err, save)
        self.drop_freeze_frames()   # here: `down` stops the runner before _runner_end ends (MEASURED lab 5, 11-30)
        for req in sorted(ctl.glob('frostline-time-scale-*.req'), key=lambda q: q.name):
            rid = re.sub(r'[^A-Za-z0-9_-]', '', req.stem[len('frostline-time-scale-'):])[:40] or 'x'
            try:
                body = json.loads(req.read_text() or '{}')
                rid = re.sub(r'[^A-Za-z0-9_-]', '', str(body.get('id') or rid))[:40] or rid
            except (OSError, ValueError, AttributeError):
                pass
            try:
                self._reply(ctl, rid, {'ok': False, 'error': 'refused: %s before the request was taken' % why, 'n': self.n})
                req.unlink()
            except OSError:
                pass

    def _abandon(self, take):
        """review of #1136 (P1 3): the worker did not end. From here the page refuses its writes (owner check under the lock), so it
        can never move this or a later generation's clocks; the runner itself ends the take on the control page and lets time flow
        again from the last held value."""
        out = {}
        with self.lock:
            take.abandoned = True
            try:
                if self.ctl_mm is not None:
                    for off in (self.CTL_TAKE, self.CTL_SAMPLE_BOUND):
                        self.ctl_put(None, off, 0)
                    self.ctl_put(None, self.CTL_GATE_NS, 0, '<Q')
                    self.ctl_put(None, self.CTL_GATE_SEQ, (self.ctl_get(self.CTL_GATE_SEQ) + 1) & 0xffffffff, wake=True)
                    self.ctl_put(None, self.CTL_REQ, (self.ctl_get(self.CTL_REQ) + 1) & 0xffffffff, wake=True)   # hands the link back
                    out['release_requested'] = True
            except Exception as error:
                out['release_error'] = repr(error)[:200]
            try:
                if self.held:
                    out['n_after'] = self.switch(take.n_prev)['n']
            except Exception as error:
                out['clock_release_error'] = repr(error)[:200]
        return out

    def poll(self, ctl, record, err, save, frames=None, alive=None):
        self.note_dir = Path(ctl)
        if self.take_wake is not None:   # emptied before the look: a take that ends after the look signals again
            try:
                os.eventfd_read(self.take_wake)
            except BlockingIOError:
                pass
        if self.take is not None and self.take.reply is not None:   # a take ended: record it here, on the runner's thread
            self._take_done(ctl, record, err, save)
        if self.state == 'unknown' and self.take is None:   # review of #1284 (finding 3): keep trying to resume, verified
            self.recover_unknown()
        self.rest()
        for req in sorted(ctl.glob('frostline-time-scale-*.req'), key=lambda q: q.name):
            taken = req.with_suffix('.taken')
            fallback = re.sub(r'[^A-Za-z0-9_-]', '', req.stem[len('frostline-time-scale-'):])[:40] or 'x'
            try:
                os.rename(req, taken)
            except OSError:
                continue
            self.touched_at = time.monotonic()   # refused or not, somebody uses the clock (park_busy)
            try:
                body = json.loads(taken.read_text() or '{}')
                if not isinstance(body, dict):
                    raise ValueError('not an object')
            except (OSError, ValueError) as e:
                body = {'_error': 'unreadable request: %s' % str(e)[:120]}
            rid = re.sub(r'[^A-Za-z0-9_-]', '', str(body.get('id') or fallback))[:40] or fallback
            n2 = body.get('n')
            if '_error' in body:
                reply = {'ok': False, 'error': body['_error'], 'n': self.n}
            elif self.core_supports_live_time is False:
                reply = {'ok': False, 'error': self.CORE_UNSUPPORTED, 'code': 'core-lacks-d251', 'n': self.n}
            elif self.take is not None:   # review of #1284 (finding 4): typed, with the holder, so a client can say busy
                reply = {'ok': False, 'error': 'busy: a frame-step take is running (%s)' % self.take.rid, 'code': 'busy',
                         'holder': self.take.rid, 'interactive': self.take.interactive, 'n': self.n}
            elif self.state == 'unknown':   # finding 3: never hold or switch a clock whose state is not known
                reply = {'ok': False, 'error': 'refused: the clock state is unknown (%s)' % self.state_why, 'code': 'clock-unknown',
                         'n': self.n}
            elif 'frame_step' in body:
                unm = self.unmapped_settled()   # every device process must follow the held clock
                why, code = self.unmapped_refusal(unm) if unm else (FrameStep.refusal(body['frame_step'], frames, self), 'refused')
                if why:
                    reply = {'ok': False, 'error': why, 'code': code, 'n': self.n}
                else:   # the take runs on its own thread; its reply is written when it ends (top of poll)
                    self.take = FrameStep(self, Path(frames), ctl, rid, body['frame_step'], alive)
                    self.take.members = dict(self.verified or {})   # finding 7: the processes admitted (mapped, by inode)
                    self.take.start()
                    try:
                        taken.unlink()
                    except OSError:
                        pass
                    continue
            elif not isinstance(n2, int) or isinstance(n2, bool) or not 1 <= n2 <= 64:
                reply = {'ok': False, 'error': 'n must be a whole number 1..64', 'n': self.n}
            elif missing := self.unmapped_settled():
                why, code = self.unmapped_refusal(missing)
                reply = {'ok': False, 'error': why, 'code': code, 'n': self.n}
                record.setdefault('time_scale', {})['unmapped'] = missing[:32]
            else:
                seg = self.switch(n2, wall_step=body.get('wall_step') is True)
                time.sleep(self.slice / 1e9 + 0.02)   # every sliced wait has re-read the page
                reply = dict(seg, ok=True, settled_after_ms=round(self.slice / 1e6 + 20))
            self._reply(ctl, rid, reply)
            try:
                taken.unlink()
            except OSError:
                pass
            record.setdefault('time_scale', {})['segments'] = self.segments   # every segment, never cut
            record['time_scale']['n'] = self.n
            err.write(('frostline-time-scale %s\n' % json.dumps(reply)).encode())
            err.flush()
            save()


class FrameStep(threading.Thread):
    """lab 3 v180: a deterministic frame-step take on a live time page.
    Step k holds every device clock at B_k = B_0 + k * step_of(hz) (TimePage.hold), waits until the device is quiet
    (its launch cgroup's CPU minus this runner's own stays under quiet_core for quiet_ms), asks DisplayHost for one render
    (FRAMES/display.step: req = k, futex wake; DisplayHost renders at media time B_k and sets ack = k), reads that frame from
    display.present/display.rgba (nothing renders again until the next request), and only then moves the clocks to B_k+1.
    Every step therefore has exactly one composed frame. Escape hatches: a step that never goes quiet proceeds after
    quiet_budget_ms, once per step: its later waits get one window, so late work may land a frame later (marked busy); no ack within ack_timeout_s, a dead launch or a missing chain ends the take; the end
    (any way) hands DisplayHost's parked link back (take = 0) and switches the clocks back to the previous scale, continuous
    from the last B. Request: CONTROL/frostline-time-scale-<id>.req = {"id": ..., "frame_step": {"hz": 60, "frames": 90,
    "pause_at": 10, "save": "all" | "none" | [k, ...]}}; per-step log CONTROL/frostline-frame-step-<id>.jsonl, status
    CONTROL/frostline-frame-step-<id>.status, frames CONTROL/frame-step-<id>/f00000.png, reply CONTROL/frostline-time-scale-<id>.json."""
    # review of #1136: two pages. The CONTROL page is host-owned (TimePage.open_step_control,
    # CTL_* offsets: req, take, the v185 sample bound, flags, the v181 input gate). The ACK file FRAMES/display.step is written by
    # DisplayHost with pwrite under a seqlock and read here only with bounded pread on a descriptor opened relative to FRAMES with
    # O_NOFOLLOW | O_NONBLOCK and checked to be a regular file: a guest that truncates or replaces it ends the take with an error,
    # never a SIGBUS or a blocked open. ACK layout (genuine_ca_output.m struct cvack, 72 bytes):
    ACK_MAGIC, ACK_VERSION, ACK_SIZE = 0x54534c46, 2, 72
    ACK_FMT = '<8IQQdQII'
    # 12-18: the seqlock bounds (s, monotonic). 64 reads (11-18 ms) failed takes of a DisplayHost descheduled mid-write (11-29 ms)
    ACK_SETTLE_S, ACK_READ_MAX_S = 1.0, 5.0   # one odd seq this long: the writer is stuck; no whole record this long: a moving seq
    @staticmethod
    def rest_beat_steps(hz, env=None):
        """warm-up frames that cover DisplayHost's longest quiet sleep (its rest beat, read as it reads it) plus one second"""
        env = os.environ if env is None else env
        try:
            beat = int(env.get('FROSTLINE_PACING_REST_BEAT_MS') or 5000)
        except ValueError:
            beat = 5000
        beat = min(max(beat, 1000), 60000)
        return -(-(beat + 1000) * int(hz) // 1000)

    ACK_KEYS = ('magic', 'version', 'seq', 'ack', 'outcome', 'parks', 'gate_wait', 'sync_bounded', 'count', 'composed', 'media',
                'host_ns', 'sync_unavailable', 'reserved')
    FRAME_MAX = 4096   # pixels a side of a frame read from FRAMES (the largest device screen is 1320 x 2868)
    PREROLL_VSYNCS = 20   # 333 ms: longer than the hinter's live period (100 ms + 20 ms leeway) and DisplayHost's luma bucket (250 ms)

    class Cancelled(Exception):
        """the take was cancelled (the client's cancel file, finish(), or an abandoned worker)"""
    SUMMARY_KEYS = ('ok', 'id', 'error', 'code', 'interactive', 'resumed', 'idle_timeout', 'hz', 'frames', 'steps', 'composed_steps', 'unchanged_steps', 'missed', 'busy_steps', 'warmup_steps', 'warmup_busy_steps', 'start_wait_s', 'start_busy', 'd_steps', 'input_steps', 'b0_ns',
                    'stalled_steps', 'stalled_k', 'sync_bounded_steps', 'sync_bounded_k', 'frame_exact', 'inexact', 'wall_s', 'unique_frames', 'quiet_floor_core', 'n_after',
                    'cancelled', 'released', 'release_error', 'clock_release_error', 'cleanup_error', 'sync_bound_unavailable',
                    'inexact_steps', 'clock', 'save_budget_exceeded', 'base')
    HINT_GRID_VSYNCS = 6   # glass_hint.m GH_GRID_VSYNCS (lab 3 v184)
    # density-07: work that does not wait for device time (a first launch's background jobs) keeps a held device from ever going
    # quiet. Each warm-up step then spent its whole quiet budget, and 61 of them filled the freeze's 120 s (MEASURED, 4.38.16). A
    # warm-up step waits at most WARM_STEP_S, all of them together WARM_BUSY_S; after that a step moves WARM_STRIDE frames and
    # waits one quiet window. Once warmup_max frames of device time have passed, the link has fired: the chain parks when its
    # sample returns, waited for up to WARM_PARK_S of host time.
    WARM_STEP_S, WARM_BUSY_S, WARM_STRIDE, WARM_PARK_S = 0.25, 2.0, 4, 5.0
    LIMITS = {'hz': (1, 240), 'frames': (1, 7200), 'quiet_ms': (2, 100), 'quiet_budget_ms': (10, 60000), 'ack_timeout_s': (1, 600),
              'pause_timeout_s': (1, 3600), 'warmup_max': (1, 1000), 'start_quiet_s': (0, 600),
              'vsync_period_ns': (1000000, 1000000000), 'vsync_align': (1, 600), 'sample_timeout_ms': (0, 600000),
              'preroll_ns': (0, 10000000000), 'idle_timeout_s': (1, 3600)}

    @classmethod
    def refusal(cls, opts, frames, page=None):
        if not isinstance(opts, dict):
            return 'frame_step must be an object'
        if frames is None or not (Path(frames) / 'display.step').is_file():
            return 'frame step needs a device started with frame stepping (no FRAMES/display.step; CONTROL/frostline-frame-step.off.json says why)'
        if page is not None and page.ctl_mm is None:
            return 'frame step needs a device started with frame stepping (no frame-step control page)'
        for key, (lo, hi) in cls.LIMITS.items():
            v = opts.get(key)
            if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi):
                return '%s must be %s..%s' % (key, lo, hi)
        if opts.get('interactive') and opts.get('pause_at') is not None:
            return 'pause_at is for fixed takes; an interactive freeze waits for step commands'
        for key in ('dstate', 'post_quiet', 'vsync_split', 'hint_hold', 'interactive'):
            if key in opts and not isinstance(opts[key], bool):
                return '%s must be true or false' % key
        for key in ('vsync_ns', 'vsync_phase_ns', 'hint_offset_ns'):
            v = opts.get(key)
            if v is not None and (isinstance(v, bool) or not isinstance(v, int) or v < 0):
                return '%s must be a whole number of device nanoseconds' % key
        if opts.get('resume') not in (None, 'plan', 'go'):
            return 'resume must be "plan" or "go"'
        q = opts.get('quiet_core')
        if q is not None and (isinstance(q, bool) or not isinstance(q, (int, float)) or not 0 < q <= 8):
            return 'quiet_core must be 0..8 cores'
        p = opts.get('pause_at')
        if p is not None and (isinstance(p, bool) or not isinstance(p, int) or not 0 <= p < int(opts.get('frames') or 60)):
            return 'pause_at must be a step of the take'
        sv = opts.get('save', 'none')
        if not (sv in ('all', 'none') or (isinstance(sv, list) and all(isinstance(x, int) and not isinstance(x, bool) for x in sv))):
            return 'save must be "all", "none" or a list of steps'
        return None

    def __init__(self, page, frames, ctl, rid, opts, alive):
        super().__init__(name='frostline-frame-step', daemon=True)
        self.page, self.frames, self.ctl_dir, self.rid, self.alive = page, frames, ctl, rid, alive
        # review of #1136 (P1 3): cancelled by finish() (the event) or by the client (CONTROL/frostline-frame-step-<id>.cancel, written
        # when `frostline watch` gives up waiting); every wait checks both and the launch's liveness. abandoned: finish() gave up on
        # this worker; the page refuses its writes from then on.
        self.cancel_ev, self.abandoned, self._checked = threading.Event(), False, 0.0
        self.cancel_file = ctl / ('frostline-frame-step-%s.cancel' % rid)
        self.n_prev = page.n
        self.ack_fd = -1
        o = dict(opts)
        self.hz = float(o.get('hz') or 60)
        self.count = int(o.get('frames') or 60)
        # MEASURED lab 3 v180: a held idle Settings device re-checks its ~80 timed waits every 5 ms (D251), ~0.22 core in
        # bursts, so the window spans three re-check periods and the bar sits above that floor
        self.quiet_s = float(o.get('quiet_ms') or 15) / 1e3
        self.quiet_core = float(o.get('quiet_core') or 0.5)
        self.quiet_budget_s, self.step_busy = float(o.get('quiet_budget_ms') or 2000) / 1e3, False
        self.ack_timeout_s = float(o.get('ack_timeout_s') or 30)
        # lab 3 v185 (root-approved DESIGN-lab3-v185-step-keyboard.md): DisplayHost acknowledges a step whose sample has not returned
        # within this many host ms with outcome 6 (stalled: recorded per step, the take is not frame-exact there) and the clock moves,
        # so a wait inside the app or the scene queue that needs device time to pass (keyboard bring-up) cannot deadlock the take.
        # 0 = no bound (v184).
        self.sample_timeout_ms = int(o['sample_timeout_ms']) if o.get('sample_timeout_ms') is not None else 2000
        self.pause_at = o.get('pause_at')
        # frame-step lane: interactive = freeze, then the client steps (FrameStep._serve); frames = the most it may step in all
        self.interactive = o.get('interactive') is True
        self.idle_timeout_s = float(o.get('idle_timeout_s') or 300)
        if self.interactive and o.get('frames') is None:
            self.count = self.STEP_MAX * 12
        self.pause_timeout_s = float(o.get('pause_timeout_s') or 120)
        # lab 3 v181: resume "go" = the pause ends when CONTROL/frostline-frame-step-<id>.go exists (frostline watch writes every
        # input plan first, then go: several inputs all start from the same step); "plan" = when one new input plan is whole
        self.resume = o.get('resume') or 'plan'
        # and the take starts from an idle device: up to start_quiet_s for one quiet window before B_0 (MEASURED v181: a take
        # requested during post-launch work ran its first steps at 1.07 core, busy, with a 277 ms kernel stall)
        # density-07: a freeze is asked for now: it gives a device that does not go quiet 3 s, not 30, and its steps say busy
        self.start_quiet_s = float(o.get('start_quiet_s') if o.get('start_quiet_s') is not None else 3 if self.interactive else 30)
        # lab 3 v181: the app's display link keeps its live vsync grid through a take (MEASURED 6/6: in-take phase B_k - vsync =
        # (B_0 - last live vsync) mod 1/hz), so B_0 can put every frame at the same place on that grid: vsync_ns = one live vsync
        # (device ns, e.g. a motion tick's ts), vsync_phase_ns = how long after a vsync each frame is taken
        self.vsync_ns = o.get('vsync_ns')
        self.vsync_phase_ns = int(o.get('vsync_phase_ns') or 0)
        # lab 3 v183 (MEASURED, QuartzCore uprobes + darlingserver timer trace): UIKit defers each display-link frame to its
        # update cycle (CADisplayLink will-fire handler -> pending dispatch -> +[CADisplayLink dispatchDeferredDisplayLinks]).
        # Live, the link's timer fires at the vsync V and the update cycle's timers 0.4-2.1 ms later. A held step makes both
        # due at once; in every lost callback (6/6) the update cycle ran first, the link's frame stayed pending and the next
        # step's frame replaced it. The app's vsync grid is n * vsync_period_ns of device time (MEASURED: link.timestamp an
        # exact multiple of 16666667 ns in 4/4 runs), so each step first holds at the vsync inside it, waits for quiet, then
        # holds at B_k: work due by the vsync runs before work due after it, as on a device. B_0 defaults to half a period
        # after a vsync so the update cycle's timers land in the same step as their vsync.
        self.vsync_split = o.get('vsync_split', True) is not False
        self.vsync_period = int(o.get('vsync_period_ns') or 16666667)
        # lab 3 v184 (DESIGN-lab3-glass-hint-grid.md): Frostline's glass hinter (linux-ui-observer/glass/glass_hint.m) ticks on a
        # device-time grid of GH_GRID_VSYNCS = 6 vsyncs at a quarter frame after the vsync; B_0 on a vsync whose index is a
        # multiple of vsync_align puts that tick at the same place in every take. lab 3 v185: DisplayHost's glass luma adaptation
        # (arm-display/glass/glass_cpu.c fg_luma_due) measures once per FG_LUMA_GRID_VSYNCS = 15 vsyncs of the same clock, so the
        # default is 30, a multiple of both grids (6 restores v184).
        self.vsync_align = int(o.get('vsync_align') or 30)
        # lab 3 v184 (MEASURED): with B_k at vsync + P/2 the tick (vsync + hint_offset_ns, GH_GRID_OFFSET_NS = P/4) and the update
        # cycle's timers (vsync + 0.4-2.1 ms) were both due at B_k and their order changed the frame (step 24, 1 of 90); a hold
        # just before the tick moved the update cycle, and with it the display-link callback, off B_k (14 of 87 steps). So with
        # hint_hold (default on) B_k sits at vsync + 3P/16 (3.125 ms: after the update cycle's timers, before the tick) and the
        # tick gets its own hold between B_k and the next vsync: the update cycle runs at B_k, the tick alone after it, as live.
        self.hint_hold = o.get('hint_hold', True) is not False
        self.hint_offset = int(o.get('hint_offset_ns') if o.get('hint_offset_ns') is not None else 16666667 // 4)
        if self.vsync_split and self.vsync_ns is None:
            self.vsync_ns = 0
            phase = self.vsync_period * 3 // 16 if self.hint_hold else self.vsync_period // 2
            self.vsync_phase_ns = int(o.get('vsync_phase_ns') if o.get('vsync_phase_ns') is not None else phase)
        # frame-step r4 (lab 5, B9 candidate + #1284 fix kit): an idle device's paced chain sleeps up to the rest beat
        # (genuine_ca_output.m FROSTLINE_PACING_REST_BEAT_MS, default 5000, 1000..60000) on DEVICE time, so its next link can be
        # due 5 s ahead of the frozen instant; 240 warm-up frames (4 s at 60 Hz) did not reach it: "no paced link parked within
        # 240 warm-up steps" on still devices (fs4c, forge, a second freeze 15 s after the first). The bound covers the rest beat
        # and one more second.
        self.warmup_max = int(o.get('warmup_max') or max(240, self.rest_beat_steps(self.hz)))
        # lab 3 v181 (MEASURED, bpftrace of the device cgroup): the quiet rule passed while the app's main thread sat in
        # uninterruptible sleep (page-fault / compaction stalls woken by kcompactd, 12-14 ms of every 15 ms window), so half of
        # the push work ran one step later in 2 of 4 takes. A thread in D state now keeps the step from being quiet.
        self.dstate = o.get('dstate', True) is not False
        # and the clock moves on only after the device is quiet again after the render (work the render itself causes, e.g.
        # an animation-did-stop the server sends, runs at B_k in every run, not at B_k or B_k+1 by host timing)
        self.post_quiet = o.get('post_quiet', True) is not False
        sv = o.get('save', 'none')
        self.save = set(range(self.count)) if sv == 'all' else set() if sv == 'none' else set(sv)
        self.reply = None
        self.k = -1   # the step being made (-1: warm-up)
        # review of #1284: a freeze's step k is B_(k+1) (finding 5); the receipt and the B of the step before (findings 1, 6); the
        # processes admitted on the held clock (finding 7, set by poll); the take's first frame size and PNG bytes (finding 1)
        self.k_off = 1 if self.interactive else 0
        self.last_rec = self.prev_bk = self.members = self.size = self.cmd_seq = None
        self.base, self.base_logged = None, False   # frame-step r5: the counts the take's first step is compared with (_baseline)
        self.saved_take = 0
        self.preroll_ns = int(o['preroll_ns']) if o.get('preroll_ns') is not None else self.PREROLL_VSYNCS * 16666667

    cancel_why = 'the take was cancelled'

    def cancel(self, why=None):
        if why:
            self.cancel_why = why
        self.cancel_ev.set()

    def _check(self):
        """raise Cancelled once the take is cancelled, RuntimeError once the launch is gone (the files at most every 10 ms)"""
        if self.cancel_ev.is_set() or self.abandoned:
            if self.alive is not None and not self.alive():
                raise RuntimeError('the launch ended during the take')
            raise self.Cancelled(self.cancel_why)
        now = time.monotonic()
        if now - self._checked >= 0.01:
            self._checked = now
            if self.cancel_file.exists():
                self.cancel_ev.set()
                raise self.Cancelled('the client cancelled the take (it stopped waiting)')
            if self.alive is not None and not self.alive():
                raise RuntimeError('the launch ended during the take')

    # -- device CPU: the launch unit's cgroup minus this runner process (both microseconds) --
    def _cgroup_stat(self):
        try:
            cg = Path('/proc/self/cgroup').read_text().strip().split('::')[-1]
            return Path('/sys/fs/cgroup' + cg) / 'cpu.stat'
        except (OSError, IndexError):
            return None

    def _device_cpu_us(self):
        try:
            for line in self.cpu_stat.read_text().splitlines():
                if line.startswith('usage_usec '):
                    total = int(line.split()[1])
                    break
            else:
                return None
        except (OSError, ValueError):
            return None
        ru = resource.getrusage(resource.RUSAGE_SELF)
        return total - int((ru.ru_utime + ru.ru_stime) * 1e6)

    @staticmethod
    def _tstate(tid):
        """a thread's scheduler state letter ('R', 'S', 'D', ...), '' when it is gone"""
        try:
            with open('/proc/%d/stat' % tid, 'rb') as f:
                raw = f.read(512)
        except OSError:
            return ''
        i = raw.rfind(b')')
        return raw[i + 2:i + 3].decode('ascii', 'replace') if i > 0 else ''

    def _dthreads(self):
        """device threads (the launch cgroup's, not this runner's) in uninterruptible sleep now: waiting in the kernel on a page
        fault, compaction or disk, i.e. busy although they use no CPU"""
        if self.cg_threads is None:
            return []
        try:
            tids = self.cg_threads.read_text().split()
        except OSError:
            return []
        own = self.own_tids
        return [t for t in (int(x) for x in tids) if t not in own and self._tstate(t) == 'D']

    def _cpu_sample(self):
        """(time, device CPU us) of one reading, the time being the middle of the read. The old code took the time and then read
        the counter, so a stall between the two (a loaded box) put the counter's value later than its time stamp and the span
        between two samples then held less CPU than it should: a device using a whole core read as quiet (seen with the host at
        load 70: quiet_core 0.5, a busy window reported quiet after 9 ms). A read that took more than 1 ms is taken again."""
        for _ in range(8):
            a = time.monotonic()
            c = self._device_cpu_us()
            b = time.monotonic()
            if c is None or b - a <= 0.001:
                break
        return (a + b) / 2, c

    def _quiet_unmeasured(self):
        """the device's CPU cannot be read: nothing to measure, so wait one quiet window and say quiet, with no CPU figure"""
        time.sleep(self.quiet_s)
        self._check()
        return self.quiet_s, None, False, 0.0

    def _quiet(self, budget_s=None):
        """(seconds until quiet, device CPU ms meanwhile, busy, seconds waited on D-state threads): quiet = a full quiet_ms window
        under quiet_core, and (dstate) no device thread in uninterruptible sleep at its end; after one was, a whole new window.
        Busy once budget_s (quiet_budget_ms) has passed, never before one window; after a busy wait, the step's later waits get one window"""
        budget_s = (self.quiet_s + 0.005 if self.step_busy else self.quiet_budget_s) if budget_s is None else max(min(budget_s, self.quiet_budget_s), self.quiet_s + 0.005)
        t0 = time.monotonic()
        ts0, c0 = self._cpu_sample()
        if c0 is None:
            return self._quiet_unmeasured()
        hist = [(ts0, c0)]
        d_s = 0.0
        while True:
            time.sleep(0.0005)
            self._check()   # review of #1136 (P1 3): a quiet wait (up to quiet_budget_ms) ends with the launch or a cancel
            ts, c = self._cpu_sample()
            if c is None:   # the counter went away mid-check (its cgroup ended): as when the first sample has none
                return self._quiet_unmeasured()
            t = time.monotonic()
            hist.append((ts, c))
            while len(hist) > 2 and ts - hist[1][0] >= self.quiet_s:
                hist.pop(0)
            span = ts - hist[0][0]
            if span >= self.quiet_s and (c - hist[0][1]) / 1e6 <= self.quiet_core * span:
                waiting = self._dthreads() if self.dstate else []
                if not waiting:
                    return t - t0, (c - c0) / 1e3, False, d_s
                td = time.monotonic()
                self.d_seen.update(waiting)
                while waiting and time.monotonic() - t0 < budget_s:
                    time.sleep(0.0005)
                    self._check()
                    waiting = [x for x in waiting if self._tstate(x) == 'D']
                t = time.monotonic()
                d_s += t - td
                restart = self._cpu_sample()
                if restart[1] is None:
                    return self._quiet_unmeasured()
                hist = [restart]
            if t - t0 >= budget_s and span >= self.quiet_s:   # review of #2358: busy only after one whole window was checked
                self.step_busy = True
                return t - t0, (c - c0) / 1e3, True, d_s

    # -- the control page (host-owned) and the ack file (DisplayHost's) --
    def _ack(self, cancellable=True):
        """DisplayHost's ack record (a dict), read with two bounded preads under its seqlock; RuntimeError when it is not a
        whole ack file (truncated, replaced, not DisplayHost's), its seq stays odd ACK_SETTLE_S, or ACK_READ_MAX_S give no record.
        cancellable: a cancel ends the wait at its next poll; the release's read (after the cancel) waits the bounds"""
        seen, since, t0 = None, 0.0, time.monotonic()
        while True:
            raw = os.pread(self.ack_fd, self.ACK_SIZE, 0)
            if len(raw) != self.ACK_SIZE:
                raise RuntimeError('FRAMES/display.step was truncated (%d bytes)' % len(raw))
            rec = dict(zip(self.ACK_KEYS, struct.unpack(self.ACK_FMT, raw)))
            if rec['magic'] != self.ACK_MAGIC or rec['version'] != self.ACK_VERSION:
                raise RuntimeError('FRAMES/display.step is not a DisplayHost ack file (version 2)')
            again = os.pread(self.ack_fd, 4, 8)
            if not rec['seq'] & 1 and len(again) == 4 and struct.unpack('<I', again)[0] == rec['seq']:
                return rec
            now = time.monotonic()
            since, seen = since if rec['seq'] == seen else now, rec['seq']
            if now - since >= self.ACK_SETTLE_S:
                raise RuntimeError('FRAMES/display.step stayed mid-write (seqlock) for %g s' % self.ACK_SETTLE_S)
            if now - t0 >= self.ACK_READ_MAX_S:
                raise RuntimeError('FRAMES/display.step gave no whole record (seqlock) in %g s' % self.ACK_READ_MAX_S)
            if cancellable:
                self._check()
            time.sleep(0.0001 if now - t0 < 0.01 else 0.001)

    def _put(self, off, value, fmt='<I', wake=False):
        self.page.ctl_put(self, off, value, fmt, wake)

    def _open_gate(self, b):
        """let the injector send input due up to device time b (gate_ns, then gate_seq + 1 and a futex wake)"""
        P = self.page
        self._put(P.CTL_GATE_NS, int(b), '<Q')
        self._put(P.CTL_GATE_SEQ, (P.ctl_get(P.CTL_GATE_SEQ) + 1) & 0xffffffff, wake=True)

    def _request(self, timeout_s, cancellable=True):
        """one request; (ack outcome, host seconds, ack record) or (None, seconds, None) on timeout, a dead launch or a cancel
        (timeout_s is checked between ack reads, so a read of a slow or hostile writer can pass it by up to ACK_READ_MAX_S)"""
        self.req = (self.req + 1) & 0xffffffff
        self._put(self.page.CTL_REQ, self.req, wake=True)
        t0 = time.monotonic()
        while True:
            rec = self._ack(cancellable)
            if rec['ack'] == self.req:
                return rec['outcome'], time.monotonic() - t0, rec
            if time.monotonic() - t0 > timeout_s or (self.alive is not None and not self.alive()):
                return None, time.monotonic() - t0, None
            if cancellable:
                self._check()
            time.sleep(0.0003)

    @staticmethod
    def _open_leaf(dir_fd, name, flags):
        """a regular file in FRAMES, never a link, FIFO or device, and never a blocking open"""
        fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dir_fd)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise RuntimeError('FRAMES/%s is not a regular file' % name)
        return fd

    def _frame(self):
        """the presented frame: ((present count, render media, w, h, bytes), None) read between two equal even seqs, or (None, why).
        Review of #1284 (finding 1): the header is the device's to write, so it must be version 1 and the frame the device's own size
        (the sizes the runner launched it with, else the take's first frame): never a read larger than the device's screen"""
        hdr = os.pread(self.pres_fd, 64, 0)
        if len(hdr) < 64:
            return None, 'the present header is short'
        magic, ver, seq, count, _ns, media, _pm, w, h = struct.unpack_from('<IIQQQddII', hdr, 0)
        if magic != 0x52504c46 or ver != 1:
            return None, 'the present header is not version 1'
        if seq & 1:
            return None, 'the present was mid-write'
        sizes = self.page.screens or ([self.size] if self.size else None)
        if not 0 < w <= self.FRAME_MAX or not 0 < h <= self.FRAME_MAX or (sizes and (w, h) not in sizes):
            return None, "the present is %dx%d, not the device's size" % (w, h)
        px = os.pread(self.fb_fd, w * h * 4, 0)
        again = os.pread(self.pres_fd, 16, 0)
        if len(again) < 16 or struct.unpack_from('<Q', again, 8)[0] != seq or len(px) != w * h * 4:
            return None, 'the present changed during the read'
        if self.size is None:
            self.size = (w, h)
        return (count, media, w, h, px), None

    # display.present's header ('FLPR') and, at byte 64, L4-0164's compose counter ('FLCO', genuine_ca_output.m struct cvcompose)
    PRESENT_MAGIC, COMPOSE_MAGIC = int.from_bytes(b'FLPR', 'little'), int.from_bytes(b'FLCO', 'little')

    def _live_counts(self):
        """DisplayHost's present and compose counts as display.present holds them now: present count at byte 16 under the present
        seqlock (byte 8), compose count at byte 80 under its own seqlock (byte 72, magic 'FLCO' at 64). (present, composed), or None
        when no whole read was had. An extension never written (all zero) means nothing has composed yet: 0."""
        for _ in range(64):
            a, b = os.pread(self.pres_fd, 96, 0), os.pread(self.pres_fd, 96, 0)
            if len(a) == 96 and a == b:
                magic, ver, seq, count = struct.unpack_from('<IIQQ', a, 0)
                cmagic, cver, cseq, composed = struct.unpack_from('<IIQQ', a, 64)
                if magic != self.PRESENT_MAGIC or ver != 1:
                    return None
                if not seq & 1 and not cseq & 1:
                    if (cmagic, cver) == (self.COMPOSE_MAGIC, 1):
                        return count, composed
                    return (count, 0) if not (cmagic or cver or cseq or composed) else None
            time.sleep(0.0001)
        return None

    def _baseline(self, rec):
        """frame-step r5 (lab 5 r4: step 0 dropped on every device, "N compositions for one render request"): DisplayHost sets the
        ack's count and composed only when it acknowledges a request (cvstep_ack); a park, the gate and the sync count republish
        them unchanged. Before a take's first step they are therefore the previous take's release, or 0 on a device that never
        took one, and step 0 counted every live composition since then (47 on a Settings freeze after a tap). The first step is
        compared with the counts display.present holds at the freeze. Unread: the ack's (fail closed: step 0 is then not exact)."""
        live = self._live_counts()
        self.base = {'ack_present': rec['count'], 'ack_composed': rec['composed']}
        if live is None:
            self.base['unread'] = True
            return rec
        self.base.update(present=live[0], composed=live[1])
        return dict(rec, count=live[0], composed=live[1])

    @staticmethod
    def png(path, w, h, rgba, bgra=False):
        """display.rgba is RGBA (frostline look --out reads it so); written as RGB like frostline_record.png, so a pixel
        with alpha 0 keeps its colour. Lab 3 v186: this was a BGRA swap, which exported every take frame with R and B exchanged.
        A sharp picture comes as BGRA (bgra). Returns the bytes written."""
        rgb = bytearray(w * h * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = rgba[2 if bgra else 0::4], rgba[1::4], rgba[0 if bgra else 2::4]
        row = w * 3
        raw = b''.join(b'\x00' + bytes(rgb[y * row:(y + 1) * row]) for y in range(h))
        import zlib

        def chunk(tag, data):
            return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)
        data = (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)) +
                chunk(b'IDAT', zlib.compress(raw, 1)) + chunk(b'IEND', b''))
        Path(path).write_bytes(data)
        return len(data)

    SAVE_TAKE_MAX, SAVE_DEVICE_MAX = 1 << 30, 4 << 30   # review of #1284 (finding 1): PNG bytes a take, and a device's takes, may write

    def _save(self, k, out_dir, w, h, px, out, bgra=False):
        """frame k's PNG, only for a frame verified whole and within both byte budgets; True when written"""
        if self.saved_take >= self.SAVE_TAKE_MAX or self.page.saved_bytes >= self.SAVE_DEVICE_MAX:
            out['save_budget_exceeded'] = True
            return False
        n = self.png(out_dir / ('f%05d.png' % k), w, h, px, bgra)
        self.saved_take += n
        self.page.saved_bytes += n
        return True

    # -- a sharp picture of the held moment (`frame step --scale`, and `look --scale native` of a held screen) --
    # DisplayHost renders the layer tree once more, larger, when a render finds NATIVE_REQ ("<seq> <scale>", 0: the apps' own scale):
    # genuine_ca_output.m renderNativeShot, right before the frame of that render. There it shows what the render BEFORE it showed: the
    # app's commits of a step come in with that step's own frame (MEASURED, a push in Settings: a picture asked for with the step was
    # nearer to the last step's frame in 23 of 50 cases). So a step is made and checked as ever, then its picture is asked for, and the
    # same held moment is rendered a second time. That counts only when the frame on screen is the same after it, pixel for pixel.
    # DisplayHost learns of the file from a watch of its own, in host time: a request it had not heard of is made again.
    NATIVE_REQ, SHARP_TRIES, SHARP_LATE, SHARP_HEARD_S, SHARP_ASKED_S = 'frostline-native-shot.req', 3, 8, 0.05, 2.0
    scale, shown = 1, None   # of the command that runs (1: the presented frame itself); the sha of the frame on screen

    def _sharp_ask(self, scale):
        seq = int.from_bytes(os.urandom(6), 'little') | 1   # only an answer to this number counts
        tmp = '.frostline-sharp-%d' % seq
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644, dir_fd=self.frames_fd)
        try:
            os.write(fd, b'%d %d\n' % (seq, scale))
        finally:
            os.close(fd)
        os.rename(tmp, self.NATIVE_REQ, src_dir_fd=self.frames_fd, dst_dir_fd=self.frames_fd)
        return seq

    def _sharp_read(self, seq, w, h):
        """DisplayHost's answer to SEQ for a frame of W x H: ((scale, bytes), None) or (None, why). The files are the device's to
        write: bounded reads, and only the size the frame has at the scale it names"""
        try:
            fd = self._open_leaf(self.frames_fd, 'frostline-native-shot-%d.json' % seq, os.O_RDONLY)
            try:
                said = json.loads(os.pread(fd, 4096, 0))
            finally:
                os.close(fd)
            n = said.get('scale')
            if said.get('ok') is not True:
                return None, 'DisplayHost could not render it: %s' % re.sub(r'[^ -~]', '?', str(said.get('error')))[:80]
            if isinstance(n, bool) or n not in (1, 2, 3) or (said.get('w'), said.get('h')) != (w * n, h * n):
                return None, "its size is not the screen's"
            fd = self._open_leaf(self.frames_fd, 'frostline-native-shot-%d.bgra' % seq, os.O_RDONLY)
            try:
                size = w * n * h * n * 4
                px = os.pread(fd, size + 1, 0)
            finally:
                os.close(fd)
            return ((n, px), None) if len(px) == size else (None, 'its pixels are not whole')
        except FileNotFoundError:
            return None, 'DisplayHost did not answer'
        except (OSError, ValueError, AttributeError, RuntimeError) as error:
            return None, 'its answer could not be read (%s)' % type(error).__name__

    def _sharp_drop(self, seq):
        """nothing of request SEQ stays in the device's folder"""
        for name in ('frostline-native-shot-%d.json' % seq, 'frostline-native-shot-%d.bgra' % seq):
            with contextlib.suppress(OSError):
                os.unlink(name, dir_fd=self.frames_fd)
        with contextlib.suppress(OSError, RuntimeError):
            fd = self._open_leaf(self.frames_fd, self.NATIVE_REQ, os.O_RDONLY)
            try:
                ours = os.pread(fd, 64, 0).startswith(b'%d ' % seq)
            finally:
                os.close(fd)
            if ours:
                os.unlink(self.NATIVE_REQ, dir_fd=self.frames_fd)

    def _render_again(self):
        """one more render of the held moment, no step: (whether the frame on screen is still the same, pixel for pixel; the frame). The
        next step is compared with what this render left (its receipt and its frame)"""
        outcome, _, rec = self._request(self.ack_timeout_s)
        if outcome is None:
            self._check()
            raise RuntimeError('no frame-step ack within %ss at a second render (DisplayHost or the launch ended?)' % self.ack_timeout_s)
        if outcome == 3:
            raise RuntimeError('DisplayHost had no paced link at a second render (scene closed or relaunched)')
        self.last_rec, self.sync_bounded_n = rec, rec['sync_bounded']
        fr, _ = self._frame()
        before, self.shown = self.shown, None if fr is None else hashlib.sha256(fr[4]).hexdigest()
        return outcome in (1, 2) and self.shown is not None and self.shown == before, fr

    def _sharp(self, seq, w, h):
        """the sharp picture of the step that was just made, asked for as SEQ: _sharp_read's answer, after up to SHARP_TRIES requests,
        and the frame it shows when that is a later one than the step's. An app's thread that runs on host time can finish work of the
        held moment after the step's render (seen on a busy machine): that work belongs to this moment, so the moment is
        rendered until the screen stands, up to SHARP_LATE times"""
        tries, late, later = self.SHARP_TRIES, self.SHARP_LATE, None
        while True:
            stood, fr = self._render_again()
            got, why = self._sharp_read(seq, w, h) if stood else (None, 'the screen did not stand still at the held moment')
            self._sharp_drop(seq)
            if stood:
                tries -= 1
            else:
                late, later = late - 1, fr
            if got is not None or not tries or not late or (later is not None and later[2:4] != (w, h)):
                return got, why, later
            seq = self._sharp_ask(self.scale)
            if not stood:
                self._quiet()
            time.sleep(self.SHARP_HEARD_S)

    def _render_asked(self):
        """the command `render`: somebody else's request for a sharp picture (the control server's, look --scale native) is answered
        from the held moment. It may come a little before the request's file does. None, or why it was not answered"""
        def asked():
            try:
                return stat.S_ISREG(os.stat(self.NATIVE_REQ, dir_fd=self.frames_fd, follow_symlinks=False).st_mode)
            except OSError:
                return False
        until = time.monotonic() + self.SHARP_ASKED_S
        while not asked():
            if time.monotonic() > until:
                return 'nobody asked for a picture'
            self._check()
            time.sleep(0.002)
        for _ in range(self.SHARP_TRIES):
            time.sleep(self.SHARP_HEARD_S)
            self._render_again()
            if not asked():   # DisplayHost takes the request away as it renders
                return None
        return 'DisplayHost did not take the request'

    def _status(self, **kw):
        tmp = self.ctl_dir / ('.frostline-frame-step-%s.status.tmp' % self.rid)
        if getattr(self, 'interactive', False):   # frame-step lane: a client finds the freeze by this flag in every state
            kw.setdefault('interactive', True)
            kw.setdefault('scales', [1, 2, 3])   # a client asks an older runner for no sharp picture
        tmp.write_text(json.dumps(dict(kw, id=self.rid, t=round(time.monotonic() - self.t0, 3))))
        os.replace(tmp, self.ctl_dir / ('frostline-frame-step-%s.status' % self.rid))

    def _late(self):
        """review of #1284 (finding 7): device processes that started after admission and have not mapped this page (by inode), or
        'membership unknown'; the processes found mapped join the admitted set"""
        if self.members is None:
            return ['membership unknown (the take was not admitted by the runner)']
        unm = self.page.unmapped(skip=self.members)
        if self.page.verified is not None:
            self.members = dict(self.page.verified)
        return unm

    PAST_NS = 3   # a hold lies this much further past the display's grid with every step

    @classmethod
    def step_of(cls, hz):
        """a step in whole device ns, always a little MORE than 1/HZ s: at 60 Hz the display's own 16666667 and PAST_NS.
        Steps of exactly 1/HZ s put a later hold on the very moment an animation ends, when it began on a hold and lasts whole frames. An
        app's run loop then loses Core Animation's timer for good: it rings at the hold, finds the end a rounding error away, sets its next
        date, and on a clock that stands still that date is the moment it just rang at. A run loop takes a date set by the timer's own
        callout only when it is later than that; else it goes on by the timer's interval, here 504911232 s. No end of an animation is
        told to the app from then on until something else wakes it: a sheet stays half open, or the next touch is dropped
        because the last one still counts as closing (MEASURED on a busy machine, three of three losses on the step's own hold).
        A hold past the end finds it due. What is due is asked in seconds since the machine's start, a double: its steps are 2 ns after
        100 days and 7.5 ns after 400, so the third of a ns a step that 16666667 has over 1/60 s is not enough there."""
        return int(1e9 / hz) + 1 + cls.PAST_NS

    def _step(self, k, out, hashes, log, out_dir):
        """one frame-step k: hold at B_k (and the vsync and glass tick inside it), wait for quiet, open the input gate when input
        waits, ask DisplayHost for its one render, read and hash the presented frame, settle again; the step's log row.
        Review of #1284 (findings 1, 5, 6): a STEP is one frame interval of device time and one render request answered by exactly
        one composition (or a verified unchanged frame). The row says whether the frame is whole and is the one the receipt names
        ('presented') and whether the step was exact ('exact': presented, one vsync slot, quiet, not bounded or stalled, input
        on time, every device process on the held clock); 'inexact' lists why not. A freeze sits at B_0, the frame on screen, so
        its step k is held at B_(k+1): the first step moves time by one frame like every other (a fixed take's frame 0 is B_0)."""
        b = self.b
        self.k = k
        kk = k + self.k_off
        v_s, self.step_busy = None, False   # a busy wait ends the step's budget (_quiet)
        if kk:
            bk = self.b0 + kk * self.step_ns
            v = bk // self.vsync_period * self.vsync_period
            past = kk * self.PAST_NS   # every hold of this step is past its place on the grid by as much as B_k is (step_of)
            if self.vsync_split and b < v < bk:   # the vsync inside this step first
                grid = self.vsync_period * self.HINT_GRID_VSYNCS   # the hinter's grid, not the B_0 alignment (v185)
                t_hint = (v - 1 - self.hint_offset) // grid * grid + self.hint_offset   # the last tick before v
                n_s = None
                if self.hint_hold and b < t_hint < v:   # the glass hinter's tick alone, before the vsync
                    self.page.hold(min(t_hint + past, v), owner=self)
                    h_hint = time.monotonic_ns()
                    n_s, _, n_busy, n_d = self._quiet()
                    self.hint_rows[k] = {'hint_ms': round(n_s * 1e3, 2), 'h_hint': h_hint}
                self.page.hold(min(v + past, bk), owner=self)
                h_vsync = time.monotonic_ns()
                v_s, _, v_busy, v_d = self._quiet()
                if n_s is not None:
                    v_busy, v_d = v_busy or n_busy, v_d + n_d
            b = bk = self.b = self.page.hold(bk, owner=self)
        else:
            bk = self.b0
        h_hold = time.monotonic_ns()   # lab 3 v181: host CLOCK_MONOTONIC marks (trace correlation)
        q_s, q_cpu, busy, q_d = self._quiet()
        if v_s is not None:
            busy, q_d = busy or v_busy, q_d + v_d
        gate = None
        if self._ack()['gate_wait']:   # input is due at B_k: it goes out now, after the step's own work, then quiet again
            self._open_gate(bk)
            g_s, g_cpu, g_busy, g_d = self._quiet()
            gate = {'gate_ms': round(g_s * 1e3, 2), 'gate_cpu_ms': g_cpu if g_cpu is None else round(g_cpu, 2)}
            busy, q_d = busy or g_busy, q_d + g_d
            out['input_steps'] += 1
        h_pass = time.monotonic_ns()
        pre = self.last_rec
        outcome, ack_s, rec = self._request(self.ack_timeout_s)
        if outcome is None:
            self._check()
            raise RuntimeError('no frame-step ack within %ss at step %d (DisplayHost or the launch ended?)' % (self.ack_timeout_s, k))
        if outcome == 3:
            raise RuntimeError('DisplayHost had no paced link at step %d (scene closed or relaunched)' % k)
        self.last_rec = rec
        if outcome == 6:   # v185: the sample did not return within the bound; the frame is whatever was presented
            out['stalled_steps'] = out.get('stalled_steps', 0) + 1
            out.setdefault('stalled_k', []).append(k)
        sb = rec['sync_bounded']
        if rec['sync_unavailable']:
            out['sync_bound_unavailable'] = True
        sync_bounded = sb != self.sync_bounded_n
        self.sync_bounded_n = sb
        if sync_bounded:   # v186: rendered what CA had applied at B_k; a commit held for device time was not waited for
            out['sync_bounded_steps'] = out.get('sync_bounded_steps', 0) + 1
            out.setdefault('sync_bounded_k', []).append(k)
        fr, fr_why = self._frame()
        row = {'k': k, 'b_ns': bk, 'quiet_ms': round(q_s * 1e3, 2), 'quiet_cpu_ms': q_cpu if q_cpu is None else round(q_cpu, 2),
               'busy': busy, 'ack_ms': round(ack_s * 1e3, 2), 'outcome': outcome,
               'dh_present': rec['count'], 'dh_composed': rec['composed'], 'media': rec['media'], 'dh_ms': round(rec['host_ns'] / 1e6, 2),
               'h_hold': h_hold, 'h_pass': h_pass, **(gate or {})}
        if self.base is not None and not self.base_logged:   # frame-step r5: the first row names the counts it was compared with
            row['base'], self.base_logged = self.base, True
        if sync_bounded:
            row['sync_bounded'] = True
        if v_s is not None:
            row.update(vsync_ms=round(v_s * 1e3, 2), h_vsync=h_vsync, **self.hint_rows.pop(k, {}))
        # review of #1284 (finding 1): what the host verifies of the device's receipt and frame (snap: the snapshot is whole and is
        # the one the receipt names) and (finding 6) of the step itself (tick: one interval, nothing coalesced or late)
        snap, tick = [], []
        dc, dp = rec['composed'] - pre['composed'], rec['count'] - pre['count']
        if outcome not in (1, 2):
            snap.append({6: 'stalled: the sample did not return within its bound', 5: 'nothing was composed'}.get(
                outcome, 'DisplayHost outcome %s' % outcome))
        elif outcome == 1 and dc != 1:
            snap.append('%d compositions for one render request (coalesced or extra)' % dc)
        elif outcome == 2 and dc:
            snap.append('an unchanged receipt with %d compositions' % dc)
        if dp not in (0, 1) or (dp and outcome != 1):
            snap.append('%d presents for one render request' % dp)
        if fr is None:
            row['frame'] = 'torn-or-missing'
            out.setdefault('torn_k', []).append(k)
            snap.append('frame not read: %s' % fr_why)
        else:
            count, media, w, h, px = fr
            digest = hashlib.sha256(px).hexdigest()
            if count != rec['count']:
                snap.append('the frame read is present %d but the receipt names present %d (stale or newer)' % (count, rec['count']))
            elif not dp and self.shown is not None and digest != self.shown:
                snap.append('no new present, yet the pixels differ from the previous frame')
            last = self.prev
            row.update(present=count, render_media=media, w=w, h=h, sha=digest[:16], same=digest == last)
            self.prev = self.shown = digest
            hashes.append(digest)
        sharp = None
        if self.scale != 1 and fr is not None and not snap and k in self.save:
            sharp = self._sharp_ask(self.scale)   # DisplayHost hears of it during the quiet wait that follows
        if self.prev_bk is not None:   # finding 6: a step spans exactly one display vsync (a lower rate coalesces app ticks)
            base = self.vsync_ns or 0
            crossed = (bk - base) // self.vsync_period - (self.prev_bk - base) // self.vsync_period
            if crossed != 1:
                tick.append('the step spans %d display vsyncs of %d ns (coalesced)' % (crossed, self.vsync_period))
                row['vsyncs'] = crossed
        self.prev_bk = bk
        if sync_bounded:
            tick.append('rendered under the synchronize bound (a commit held for device time was not waited for)')
        if q_d:
            row['d_ms'] = round(q_d * 1e3, 2)
        if self.post_quiet:   # the work the render set off finishes at B_k too, before the clock moves
            p_s, p_cpu, p_busy, p_d = self._quiet()
            row.update(post_ms=round(p_s * 1e3, 2), post_cpu_ms=p_cpu if p_cpu is None else round(p_cpu, 2))
            if p_d:
                row['post_d_ms'] = round(p_d * 1e3, 2)
            busy = busy or p_busy
            row['busy'] = busy
        if sharp is not None:
            t_sharp = time.monotonic()
            got, why, later = self._sharp(sharp, w, h)
            if got and later:   # the row, like the picture, is of the frame that stands at this moment
                digest = hashes[-1] = self.prev = self.shown
                row.update(present=later[0], render_media=later[1], sha=digest[:16], same=digest == last, late=True)
            row.update({'scale': got[0]} if got else {'unsaved': why}, sharp_ms=round((time.monotonic() - t_sharp) * 1e3, 2))
            if self.post_quiet:   # the second render's work, too, finishes before the clock moves
                busy = self._quiet()[2] or busy
                row['busy'] = busy
        if busy:
            tick.append('the device was not quiet within the budget (work may have run late)')
        if self._ack()['gate_wait']:   # finding 6: input that became due at B_k after this step's gate goes out a step late
            tick.append('input became due after this step\'s gate (it goes out at the next step)')
        late = self._late()
        if late:
            tick.append('device processes not on the held clock: %s' % ', '.join(late[:4]))
            row['unmapped'] = late[:8]
        if self.d_seen:   # this step waited for threads in uninterruptible sleep (count in the reply)
            row['d_threads'] = sorted(self.d_seen)[:8]
            out['d_steps'] += 1
            self.d_seen.clear()
        row['presented'] = not snap
        row['exact'] = not snap and not tick
        if snap or tick:
            row['inexact'] = snap + tick
            for why in snap + tick:
                key = re.sub(r'-?\d+', 'N', why)
                out.setdefault('inexact_why', {})[key] = out.get('inexact_why', {}).get(key, 0) + 1
        if fr is not None and not snap and k in self.save:   # finding 1: only a verified frame becomes a PNG
            if sharp is None:
                row['saved'] = self._save(k, out_dir, w, h, px, out)
            elif got:   # never the small frame in its place
                row['saved'] = self._save(k, out_dir, w * got[0], h * got[0], got[1], out, bgra=True)
            if row.get('saved') is False:
                row['unsaved'] = 'the pictures of this freeze or device are full'
        out['steps'] += 1
        out['composed_steps'] += outcome == 1
        out['unchanged_steps'] += outcome == 2   # nothing damaged: exactly the previous frame
        out['missed'] += bool(snap)
        out['inexact_steps'] = out.get('inexact_steps', 0) + bool(snap or tick)
        out['busy_steps'] += busy
        row['wall_ms'] = round((time.monotonic_ns() - h_hold) / 1e6, 2)   # frame-step lane: host time this frame cost
        log.write(json.dumps(row) + '\n')
        log.flush()   # finding 8: every row is readable before the step is answered
        self._status(state='stepping', step=k, **({'seq': self.cmd_seq} if self.cmd_seq else {}))
        return row

    # -- frame-step lane: a frozen device stepped by the client --
    STEP_MAX = 600   # frames one `step N` may ask for (10 s at 60 Hz)

    def _cmd_path(self):
        return self.ctl_dir / ('frostline-frame-step-%s.cmd' % self.rid)

    def _take_cmd(self):
        """the client's next command ({"op": "step", "n": N, "seq": S, "save": bool, "scale": 0..3}, {"op": "render", "seq": S} (a
        sharp picture of the held moment, _render_asked) or {"op": "resume", "seq": S}), taken by an
        atomic rename (a command is answered once), or None. A command that cannot be read is answered with an error. Review of
        #1284 (finding 4): the client publishes it exclusively (a link that fails when one is there) while holding the slot lock,
        and the status names the command running (seq), so a second caller is told busy and no command is ever overwritten."""
        src = self._cmd_path()
        taken = src.with_suffix('.cmd-taken')
        try:
            os.rename(src, taken)
        except OSError:
            return None
        try:
            with open(taken, 'rb') as f:
                raw = f.read(4096)
            cmd = json.loads(raw or b'{}')
            if not isinstance(cmd, dict):
                raise ValueError('not an object')
        except (OSError, ValueError) as error:
            cmd = {'op': None, '_error': 'unreadable command: %s' % str(error)[:120]}
        finally:
            taken.unlink(missing_ok=True)
        cmd['seq'] = re.sub(r'[^A-Za-z0-9_-]', '', str(cmd.get('seq') or 'x'))[:40] or 'x'
        return cmd

    def _cmd_reply(self, seq, reply):
        tmp = self.ctl_dir / ('.frostline-frame-step-%s.step-%s.json.tmp' % (self.rid, seq))
        tmp.write_text(json.dumps(reply))
        os.replace(tmp, self.ctl_dir / ('frostline-frame-step-%s.step-%s.json' % (self.rid, seq)))

    def _answer_pending(self, why):
        """review of #1284 (finding 4): a command published while the freeze ended (idle expiry, cancel, the launch's end) is
        answered, never left waiting"""
        cmd = self._take_cmd()
        if cmd is not None:
            self._cmd_reply(cmd['seq'], {'ok': False, 'seq': cmd['seq'], 'code': 'ended',
                                         'error': 'the freeze ended (%s) before this command ran; nothing was stepped' % why})

    def _serve(self, out, hashes, log, out_dir):
        """frozen at B_0: every device clock held, nothing renders. Each `step` command advances N frames, each exactly one
        render at B_k, and is answered with the index of the last frame, whether the presented frame changed (pixels, per frame),
        how many of the N frames were presented whole and how many were exact (honest: a missed, torn, stalled, coalesced or late
        frame is named, never counted). The session ends on `resume`, on a cancel, when the launch ends, after idle_timeout_s
        without a command (an agent that died never leaves the device frozen), or after STEP_MAX * 12 frames; the take's finally
        gives the device its clock back."""
        fr, _ = self._frame()   # the frame on screen at the freeze: the first step's "changed" compares with it
        if fr is not None:
            self.prev = self.shown = hashlib.sha256(fr[4]).hexdigest()
        self.prev_bk = self.b0   # review of #1284 (finding 5): the first step's interval starts at the frozen instant
        out['interactive'] = True
        k, idle_from = 0, time.monotonic()
        self._status(state='frozen', step=k - 1, interactive=True, b0_ns=self.b0)
        while True:
            self._check()
            cmd = self._take_cmd()
            if cmd is None:
                if time.monotonic() - idle_from > self.idle_timeout_s:
                    out['idle_timeout'] = True
                    return
                time.sleep(0.003)
                continue
            seq, op = cmd['seq'], cmd.get('op')
            if op == 'resume':
                out['resumed'] = True
                self._cmd_reply(seq, {'ok': True, 'seq': seq, 'op': 'resume', 'index': k - 1})
                return
            if op == 'render':
                why = self._render_asked()
                self._cmd_reply(seq, {'ok': why is None, 'seq': seq, 'op': 'render', 'index': k - 1, **({'error': why} if why else {})})
                idle_from = time.monotonic()
                continue
            n, scale = cmd.get('n', 1), cmd.get('scale', 1)
            if isinstance(scale, bool) or scale not in (0, 1, 2, 3):
                self._cmd_reply(seq, {'ok': False, 'seq': seq, 'error': 'scale is 1, 2, 3 or 0 (the apps\' own)'})
                continue
            if '_error' in cmd or op != 'step' or isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= self.STEP_MAX:
                self._cmd_reply(seq, {'ok': False, 'seq': seq, 'error': cmd.get('_error') or
                                      'a command is {"op": "step", "n": 1..%d}, {"op": "render"} or {"op": "resume"}' % self.STEP_MAX})
                continue
            if k + n > self.count:
                self._cmd_reply(seq, {'ok': False, 'seq': seq, 'error': 'this freeze has %d frames left of %d; resume and freeze again'
                                      % (self.count - k, self.count)})
                continue
            save = cmd.get('save', True) is not False
            rows, t0 = [], time.monotonic()
            self.cmd_seq, self.scale = seq, scale
            self._status(state='stepping', step=k - 1, seq=seq, n=n)   # finding 4: in flight, named, before the first frame
            for _ in range(n):
                if save:
                    self.save.add(k)
                row = self._step(k, out, hashes, log, out_dir)
                rows.append(row)
                k += 1
            self.cmd_seq = None
            frames = []
            for r in rows:
                f = {'index': r['k'], 'b_ns': r['b_ns'], 'outcome': r['outcome'], 'presented': r['presented'], 'exact': r['exact'],
                     'changed': bool(r['presented'] and not r.get('same')), 'wall_ms': r['wall_ms']}
                if r['presented']:
                    f['sha'] = r['sha']
                if r.get('saved'):
                    f['saved'] = True
                    if scale != 1:
                        f['scale'] = r['scale']
                elif r.get('unsaved'):
                    f['unsaved'] = r['unsaved']
                if r.get('busy'):
                    f['busy'] = True
                if r['outcome'] == 6:
                    f['stalled'] = True
                if r.get('inexact'):
                    f['inexact'] = r['inexact']
                frames.append(f)
            dropped = [f['index'] for f in frames if not f['presented']]
            inexact = [f['index'] for f in frames if not f['exact']]
            why = {}
            for f in frames:
                for w in f.get('inexact', ()):
                    key = re.sub(r'-?\d+', 'N', w)
                    why[key] = why.get(key, 0) + 1
            # frozen again BEFORE the answer: a client that reads the status right after its answer never sees 'stepping'
            self._status(state='frozen', step=k - 1, interactive=True, b0_ns=self.b0)
            self._cmd_reply(seq, {'ok': True, 'seq': seq, 'op': 'step', 'index': k - 1, 'changed': any(f['changed'] for f in frames),
                                  'expected': n, 'presented': n - len(dropped), 'exact': n - len(inexact), 'dropped': dropped,
                                  'inexact': inexact, 'inexact_why': why, 'frame_exact': not inexact, 'clock': self.page.state,
                                  'log_rows': k, 'wall_s': round(time.monotonic() - t0, 3), 'frames': frames})
            idle_from = time.monotonic()

    def run(self):
        self.t0 = time.monotonic()
        out = {'ok': False, 'id': self.rid, 'hz': self.hz, 'frames': self.count, 'steps': 0, 'composed_steps': 0, 'unchanged_steps': 0,
               'missed': 0,
               'busy_steps': 0, 'warmup_steps': 0, 'warmup_busy_steps': 0, 'd_steps': 0, 'input_steps': 0}
        n_prev, log, started, hashes = self.page.n, None, False, []
        self.n_prev = n_prev
        frames_fd = self.frames_fd = self.pres_fd = self.fb_fd = -1
        P = self.page
        try:
            self.cpu_stat = self._cgroup_stat()
            out['cgroup_cpu_stat'] = str(self.cpu_stat)
            self.cg_threads = None if self.cpu_stat is None else self.cpu_stat.parent / 'cgroup.threads'
            try:
                self.own_tids = {int(x) for x in os.listdir('/proc/self/task')}
            except OSError:
                self.own_tids = set()
            self.d_seen = set()
            # review of #1136 (P1 1): FRAMES itself never through a link, each file relative to it, regular, opened nonblocking
            frames_fd = self.frames_fd = os.open(self.frames, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
            self.ack_fd = self._open_leaf(frames_fd, 'display.step', os.O_RDONLY)
            self.pres_fd = self._open_leaf(frames_fd, 'display.present', os.O_RDONLY)
            self.fb_fd = self._open_leaf(frames_fd, 'display.rgba', os.O_RDONLY)
            self.req = P.ctl_get(P.CTL_REQ)
            t_ack = time.monotonic()
            while (ack0 := self._ack())['ack'] != self.req:   # an earlier take's last request still unanswered
                if time.monotonic() - t_ack > 5:
                    raise RuntimeError('DisplayHost has not answered request %d (ack %d): an earlier release is still out' % (self.req, ack0['ack']))
                self._check()
                time.sleep(0.002)
            out_dir = self.ctl_dir / ('frame-step-%s' % self.rid)
            if self.interactive:
                self.page.drop_freeze_frames()
                self.page.freeze_frames.append((out_dir, self))
            if self.save or self.interactive:
                out_dir.mkdir(exist_ok=True)
            log = open(self.ctl_dir / ('frostline-frame-step-%s.jsonl' % self.rid), 'w')
            # idle floor: the device held still, nothing requested (calibrates quiet_core in the report)
            parks0 = ack0['parks']
            self._put(P.CTL_SAMPLE_BOUND, self.sample_timeout_ms)
            self.sync_bounded_n = ack0['sync_bounded']
            out['sample_timeout_ms'] = self.sample_timeout_ms
            if ack0['sync_unavailable']:
                out['sync_bound_unavailable'] = True
            self._put(P.CTL_TAKE, 1)
            started = True
            b = self.page.hold(self.page.app(time.clock_gettime_ns(time.CLOCK_MONOTONIC)), owner=self)
            self._status(state='warmup', step=-1)
            # warm-up: the link that was scheduled on the live clock runs at some held step and parks the next one
            step_ns = self.step_of(self.hz)
            frames, waited_s, covered = 0, 0.0, None   # device frames passed, host time busy steps took, when the last frame passed
            while self._ack()['parks'] == parks0:
                if self.alive is not None and not self.alive():
                    raise RuntimeError('the launch ended during warm-up')
                self._check()
                if frames >= self.warmup_max:
                    covered = covered or time.monotonic()
                    if time.monotonic() - covered >= self.WARM_PARK_S:
                        raise RuntimeError('no paced link parked within %d warm-up steps' % self.warmup_max)
                    time.sleep(0.002)
                    continue
                stride = 1 if waited_s < self.WARM_BUSY_S else min(self.WARM_STRIDE, self.warmup_max - frames)
                b = self.page.hold(b + step_ns * stride, owner=self)
                frames += stride
                out['warmup_steps'] += 1
                q_s, _, q_busy, _ = self._quiet(min(self.WARM_STEP_S, self.WARM_BUSY_S - waited_s))
                if q_busy:
                    waited_s += q_s
                    out['warmup_busy_steps'] += 1
                self.d_seen.clear()
            if self.preroll_ns:   # review of #1136 (P2 5): the glass hinter's live tick fires in here and switches it to the take
                # grid (glass_hint.m), and B_0's hint and luma buckets are never the warm-up's (no render runs while the link is parked)
                b = self.page.hold(b + self.preroll_ns, owner=self)
                out['preroll_ns'] = self.preroll_ns
            ts = time.monotonic()
            while time.monotonic() - ts < self.start_quiet_s:   # an idle device first (post-launch work, an earlier action)
                if not self._quiet(self.start_quiet_s - (time.monotonic() - ts))[2]:
                    break
                if self.alive is not None and not self.alive():
                    raise RuntimeError('the launch ended before the take started')
                self._check()
            else:
                out['start_busy'] = self.start_quiet_s > 0
            out['start_wait_s'] = round(time.monotonic() - ts, 3)
            self.d_seen.clear()
            c0, f0 = self._device_cpu_us(), time.monotonic()
            time.sleep(0.2)
            c1, f1 = self._device_cpu_us(), time.monotonic()
            if c0 is not None and c1 is not None:
                out['quiet_floor_core'] = round((c1 - c0) / 1e6 / (f1 - f0), 4)
            if self.vsync_ns is not None:   # the first frame at vsync + phase after the warm-up's last held time
                period = self.vsync_period * self.vsync_align if self.vsync_split else 1e9 / self.hz
                off = (b - self.vsync_ns - self.vsync_phase_ns) % period
                b = self.page.hold(b + int(round(period - off)) if off else b, owner=self)
                out['vsync_phase_ns'] = self.vsync_phase_ns
            b0 = out['b0_ns'] = b
            out['vsync_split'] = self.vsync_split
            if self.vsync_split:
                out['vsync_align'] = self.vsync_align
                out['hint_hold'] = self.hint_hold
            self.hint_rows, self.prev, self.b, self.b0, self.step_ns = {}, None, b, b0, step_ns
            # review of #1284 (finding 6): each step's receipt is compared with the one before it; the first with the counters now
            self.last_rec = self._baseline(self._ack())
            out['base'] = self.base
            if self.interactive:   # frame-step lane: frozen; the client steps it (freeze / step N / resume)
                self._serve(out, hashes, log, out_dir)
            for k in (() if self.interactive else range(self.count)):
                self._step(k, out, hashes, log, out_dir)
                if self.pause_at is not None and k == self.pause_at:   # hold here until an input plan arrives (picked up at k+1)
                    before = {n for n in guest_names(guest_root(self.frames.parent), self.frames) if n.startswith('frostline-input-plan-')}
                    go = self.ctl_dir / ('frostline-frame-step-%s.go' % self.rid)
                    tp = time.monotonic()   # before `paused` is written: the wait covers all the time a client sees the take paused
                    self._status(state='paused', step=k)
                    seen = {}   # a new plan counts once its size is non-zero and steady for 60 ms (a whole file, never half)
                    while time.monotonic() - tp < self.pause_timeout_s:
                        self._check()   # review of #1136 (P1 3): a client that gave up, or a launch that ended, ends the pause
                        if self.resume == 'go':
                            if go.exists():
                                break
                            time.sleep(0.005)
                            continue
                        for name in guest_names(guest_root(self.frames.parent), self.frames):
                            if name.startswith('frostline-input-plan-') and name not in before:
                                st = guest_lstat(guest_root(self.frames.parent), self.frames / name)
                                if st is None:
                                    continue
                                if seen.get(name, (None,))[0] != st.st_size:
                                    seen[name] = (st.st_size, time.monotonic())
                        if any(sz > 0 and time.monotonic() - t >= 0.06 for sz, t in seen.values()):
                            break
                        time.sleep(0.02)
                    else:
                        out['pause_timed_out'] = True
                    out['pause_wait_s'] = round(time.monotonic() - tp, 3)
                    self._status(state='stepping', step=k)
            out['unique_frames'] = len(set(hashes))
            out['sha_all'] = hashlib.sha256(''.join(hashes).encode()).hexdigest()[:16]
            out['ok'] = True
        except self.Cancelled as error:   # review of #1136 (P1 3): the client gave up or the generation ended; the clock goes back
            out.update(cancelled=True, error='cancelled: %s' % error)
        except Exception as error:   # any failure ends the take; the finally gives the device its clock back
            out['error'] = '%s: %s' % (type(error).__name__, str(error)[:300])
        finally:
            if started:   # review of #1136 (P1 2): a release that is not acknowledged is an error, never a null field
                try:
                    self._put(P.CTL_TAKE, 0)
                    self._put(P.CTL_SAMPLE_BOUND, 0)
                    self._open_gate(0)   # a waiting injector sees take 0 and sends at once
                    rel = self._request(5.0, cancellable=False)[0]   # the parked link runs as a normal tick
                    out['released'] = rel
                    if rel != 4:
                        out['release_error'] = ('no release ack from DisplayHost within 5 s' if rel is None else
                                                'DisplayHost answered the release with outcome %s, not 4' % rel)
                except Exception as error:
                    out['release_error'] = repr(error)[:200]
            try:
                if self.page.held and not self.abandoned:
                    seg = self.page.switch(n_prev, owner=self)
                    out['n_after'] = seg['n']
            except Exception as error:
                out['clock_release_error'] = repr(error)[:200]
            try:   # lab 3 v185: a cleanup error is recorded; it never costs the reply
                for fd in (self.ack_fd, self.pres_fd, self.fb_fd, frames_fd):
                    if fd >= 0:
                        os.close(fd)
                self.ack_fd = self.pres_fd = self.fb_fd = self.frames_fd = -1
                if log is not None:
                    log.close()
                self.cancel_file.unlink(missing_ok=True)
            except Exception as error:
                out['cleanup_error'] = repr(error)[:200]
            # review of #1136 (P2 4): frame-exact only when every step has its whole frame and the device was given back cleanly
            inexact = []
            if not out['ok']:
                inexact.append('the take did not run to its end')
            if out.get('stalled_steps'):   # v185: a stalled step is never claimed frame-exact
                inexact.append('%d stalled steps' % out['stalled_steps'])
            if out['missed']:
                inexact.append('%d steps without a composed whole frame (missed or torn)' % out['missed'])
            if out['ok'] and len(hashes) != out['steps']:
                inexact.append('%d of %d steps hashed' % (len(hashes), out['steps']))
            for key in ('release_error', 'clock_release_error', 'cleanup_error'):
                if key in out:
                    inexact.append('%s: %s' % (key, out[key]))
            if out.get('inexact_steps'):   # review of #1284 (findings 1, 6): a step that was not verified exact is never claimed
                inexact.append('%d of %d steps not exact (%s)' % (out['inexact_steps'], out['steps'], '; '.join(
                    '%s x%d' % (w, c) for w, c in sorted(out.get('inexact_why', {}).items(), key=lambda x: -x[1])[:4])))
            if self.page.state == 'unknown':   # finding 3: the device's clock state is not known
                inexact.append('the clock state is unknown: %s' % self.page.state_why)
            out['clock'] = self.page.state
            out['frame_exact'] = not inexact
            if inexact:
                out['inexact'] = inexact
            if out['ok'] and ('release_error' in out or 'clock_release_error' in out):   # the device is not as the take found it
                out['ok'] = False
                out['error'] = 'the take ran, but the device was not given back cleanly: %s' % '; '.join(inexact)[:300]
            out['wall_s'] = round(time.monotonic() - self.t0, 3)
            try:
                self._status(state='done', ok=out['ok'], clock=self.page.state)
                if self.interactive:   # review of #1284 (finding 4): a command that arrived as the freeze ended gets its answer
                    self._answer_pending('resumed' if out.get('resumed') else 'idle timeout' if out.get('idle_timeout') else
                                         out.get('error') or 'ended')
            except OSError:
                pass
            self.reply = out
            self.page.take_ready()


TIME_PAGE = {}   # 'page': the device's TimePage when --time-scale-live
class SpilledList:
    """lab 2 t174: stands for a per-entry list of the resource view record that lives in a file for the life of the launch."""
    __slots__ = ('count',)

    def __init__(self, count):
        self.count = count


VIEW_SPILL_KEYS = ('base_layer_links', 'base_layer_hardlinks', 'bundle_executable_links', 'addition_copies')
VIEW_SPILL_LATE_KEYS = ('symlinks',)   # an iOS that brings its own library cache has all of its view's links here (27.2: 61,677, 26.5: 1,141)
VIEW_SPILL_MIN = 2000
VIEW_SPILL_FILE = 'view-record-lists.json'
VIEW_SPILL_KEPT = 'view-record-lists.kept'   # beside a spill kept for diagnosis: `frostline gc` retention reads it
RUNNER_LOCK = 'runner.lock'   # flocked for this runner's whole life, parks included: retention reads a free one as a runner gone


def take_runner_lock(run):
    """RUN's RUNNER_LOCK, flocked for life (the process's end frees it), locked before it has its name: never free while we live"""
    fd = os.open(run / (RUNNER_LOCK + '.new'), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    os.rename(run / (RUNNER_LOCK + '.new'), run / RUNNER_LOCK)
    return fd


def end_on_term(control, write_pid=True):
    """root 12-13: on run.sh's SIGTERM before the unit's kill (frostline_unit end_runner), write CONTROL/ended {status: its word in
    CONTROL/ending, reason, utc} and die of the signal. Advisory: a kill or a crash writes none. The parked Go worker: runner.go."""
    def ended(signum, frame):
        lsd_keep_ends()
        with contextlib.suppress(OSError):
            why = (Path(control) / 'ending').read_text()[:32].strip() if (Path(control) / 'ending').exists() else ''
            (Path(control) / '.ended.tmp').write_text(json.dumps({'status': why or 'terminated', 'reason': 'runner-end' if why else 'sigterm', 'utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}))
            os.rename(Path(control) / '.ended.tmp', Path(control) / 'ended')
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        os.kill(os.getpid(), signal.SIGTERM)
    signal.signal(signal.SIGTERM, ended)
    write_pid and (Path(control) / 'runner.pid').write_text(str(os.getpid()))
    signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGTERM})   # the Go worker execs back with it blocked (runner.go)


def spill_off(full_record):
    return full_record or fl_switch('FROSTLINE_VIEW_SPILL') == '0'


def spill_view_lists(view, run_dir, full_record=False, keys=VIEW_SPILL_KEYS):
    """lab 2 t174: the resource view record carries one dict per file the view links (67,755 for the base layer alone: 40 MB of
    JSON, about 85 MiB of Python objects in this runner for the whole life of every device; MEASURED lab 2 t174 with tracemalloc). The
    only readers are save() (which elides lists over 64 entries) and resource_view.after() when the launch ends. Write the big lists
    to the run directory (0600, digest kept in the record) and keep a count in their place; restore_view_lists() brings them back
    for after(). Returns the view unchanged when nothing is large, when the launch asked for --full-record (its result.json carries
    every list, so nothing may stand in for one: the record is byte for byte what it was before the spill), or when
    FROSTLINE_VIEW_SPILL=0. There is one file. A stored view keeps them in a file of its own from its second start on (view_cache._short):
    only the counts are put in then, and nothing is written here."""
    if isinstance(view, dict) and view.get('spilled_lists'):
        view.update({k: SpilledList(n) for k, n in view['spilled_lists']['keys'].items()})
        return view
    if spill_off(full_record) or not isinstance(view, dict):
        return view
    big = {k: view[k] for k in keys if isinstance(view.get(k), list) and len(view[k]) >= VIEW_SPILL_MIN}
    if not big:
        return view
    path = Path(run_dir) / VIEW_SPILL_FILE
    data = json.dumps(big, separators=(',', ':')).encode()
    guest_write(run_dir, path, data, 0o600)   # SEC-H2: never through a link or FIFO the guest put at the name
    counts = {k: len(v) for k, v in big.items()}
    for k, n in counts.items():
        view[k] = SpilledList(n)
    view['spilled_lists'] = {'path': str(path), 'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data), 'keys': counts}
    return view


def spill_view_lists_late(record, run_dir, full_record=False):
    """The links of an iOS that brings its own library cache, once the start is over: 50 MB of this runner on 27.2, and writing them takes
    0.18 s, which a start would wait for (both MEASURED). A phone that ends before has them still in memory. Never fails a phone. This is for
    the first start on a stored view and for a view of the launch's own: later starts find them in the stored view's file (view_cache.install's long)."""
    with contextlib.suppress(OSError):
        if isinstance(record.get('resource_view'), dict):
            record['resource_view'] = spill_view_lists(record['resource_view'], run_dir, full_record, VIEW_SPILL_LATE_KEYS)


def restore_view_lists(view):
    """lab 2 t174: the inverse of spill_view_lists, for resource_view.after(). The file's digest must match; it is read as a guest file
    below the run folder, at most the bytes the spill wrote."""
    spilled = view.get('spilled_lists') if isinstance(view, dict) else None
    if not spilled:
        return view
    if spilled.get('removed'):
        raise RuntimeError('resource view record lists were removed when the launch ended (%s)' % spilled['path'])
    stored = spilled.get('prefix')   # the lists of a stored view, in its own folder: no guest writes there, and they stay for the next launch
    data = Path(spilled['path']).read_bytes() if stored else guest_read(Path(spilled['path']).parent, spilled['path'], spilled['bytes'])
    if hashlib.sha256(data).hexdigest() != spilled['sha256']:
        raise RuntimeError('resource view record lists changed on disk (%s)' % spilled['path'])
    lists = json.loads(data.replace(*(p.encode() for p in stored)) if stored else data)
    for k, count in spilled['keys'].items():
        assert isinstance(view.get(k), SpilledList) and len(lists[k]) == count == view[k].count, 'spilled list %s does not match' % k
        view[k] = lists[k]
    del view['spilled_lists']
    return view


def drop_view_spill(run_dir):
    """The spill file is temporary view data: its one reader is restore_view_lists() for resource_view.after() when the launch ends
    (MEASURED lab 6 soak: 207 ended launches kept 7.9 GiB of it, about 39 MiB each). Remove it. unlink() never follows a link.
    -> the bytes freed (0 when there was no file), or None when the file is there and could not be removed (the caller says so in
    the record; `frostline gc` and the session end remove it again)."""
    path = Path(run_dir) / VIEW_SPILL_FILE
    try:
        size = os.lstat(path).st_size
        os.unlink(path)
    except FileNotFoundError:
        return 0
    except OSError:
        return None
    return size


def _spill_removal(freed, spilled):
    if spilled.get('prefix'):   # the stored view's
        return {}
    return {'removed': True, 'removed_bytes': freed} if freed is not None else {'removed': False, 'removal_failed': True}


def view_record_after(view, after, run_dir, full_record=False):
    """The resource view record once resource_view.after() has checked it. after() reads every list, so the spilled lists come back
    first. The last reader is done then: the file goes (drop_view_spill) and the returned record keeps what a reader of result.json
    uses, the counts (spilled_lists.keys, {elided, count} in the lists' places) and the digest of what after() checked, marked
    removed. A record that was never spilled (--full-record, a small view, FROSTLINE_VIEW_SPILL=0) is returned as after() made it.
    When the check fails the file is the evidence of what the view held: it stays (marked spilled_lists.kept_for_diagnosis, removed
    later by `frostline gc`'s retention) and the error names it."""
    spilled = view.get('spilled_lists') if isinstance(view, dict) else None
    try:
        view = after(restore_view_lists(view))
    except Exception as error:
        stored = bool(spilled and spilled.get('prefix'))
        if spilled and not spilled.get('removed') and (stored or (Path(run_dir) / VIEW_SPILL_FILE).is_file()):
            view['spilled_lists'] = dict(spilled, kept_for_diagnosis=True)   # restore() brought the lists back into this same dict
            try:
                stored or guest_write(run_dir, Path(run_dir) / VIEW_SPILL_KEPT, b'', 0o600)
            except OSError:
                pass   # the record says it too; a missing marker only lets retention remove the spill sooner
            raise RuntimeError('%r (the view lists it checked are kept in %s)' % (error, spilled['path'])) from error
        raise
    if not spilled:
        return view
    freed = drop_view_spill(run_dir)
    if isinstance(view, dict):
        for k, n in spilled['keys'].items():
            view[k] = SpilledList(n)
        view['spilled_lists'] = dict(spilled, **_spill_removal(freed, spilled))
    return view


def finish_view_spill(record, run_dir):
    """The runner's end of life: whatever path got here (a killed generation, an early error), no launch leaves
    view-record-lists.json in its run directory, except the one a failed verification kept for diagnosis. Marks the record's summary
    removed when it still names the file."""
    view = record.get('resource_view')
    spilled = view.get('spilled_lists') if isinstance(view, dict) else None
    if isinstance(spilled, dict) and spilled.get('kept_for_diagnosis'):
        return 0
    freed = drop_view_spill(run_dir) if run_dir is not None else 0
    if isinstance(spilled, dict) and not spilled.get('removed'):
        spilled.update(_spill_removal(freed, spilled))
    return freed


def view_json_default(value):
    """lab 2 t174: json.dumps hook for the launch record: a spilled list that reaches a serializer is written as the elision marker
    result.json uses for any long list, never as a crash at teardown. Anything else is not serializable, as before."""
    if isinstance(value, SpilledList):
        return {'elided': 'list', 'count': value.count}
    raise TypeError('Object of type %s is not JSON serializable' % type(value).__name__)


def release_free_heap(collect=True):
    """lab 2 t174: launch preparation builds and frees many small objects; glibc keeps the freed pages in the runner for the whole
    life of the device. Once preparation is over, hand them back (one malloc_trim, about 1 ms; MEASURED lab 2 t173: -11.7 MiB USS
    in this runner). And again when the start is over: each save() of the launch record leaves its texts of some 370 KB each in the heap
    (MEASURED on a phone at rest: ten of them, 2.4 MiB). COLLECT=False skips Python's own round, for a save on a resting phone.
    FROSTLINE_RUNNER_TRIM=0 = off. Returns True when the allocator released memory."""
    if fl_switch('FROSTLINE_RUNNER_TRIM') == '0':
        return False
    try:
        import gc
        if collect:
            gc.collect()
        trim = ctypes.CDLL(None).malloc_trim
        trim.argtypes, trim.restype = (ctypes.c_size_t,), ctypes.c_int
        return bool(trim(0))
    except (OSError, AttributeError):   # not glibc: nothing to trim
        return False


# The apps that get none of iOS's services on demand, whatever phone they run on (launcher.c services_for_app; launch.py is_settings).
SERVICES_NOT_FOR = ('com.apple.Preferences',)

# After how many seconds without anything to do a service ends that launchd may end (job_idle_end.h; launcher.c doubles it with each start).
JOB_IDLE_END_S = 30


def job_may_end_idle(job):
    """Whether a job's own launch list lets launchd end it while it has nothing to do: it counts its transactions (EnableTransactions, or
    EnablePressuredExit, which implies them), Apple does not refuse it in words (EnablePressuredExit false: locationd, lsd, notifyd and 19
    more in iOS 26.5) and it is not to be kept running whatever happens (KeepAlive true)."""
    may = job.get('EnablePressuredExit')
    return bool(may or job.get('EnableTransactions')) and may is not False and job.get('KeepAlive') is not True


def idle_end_tags(jobs, demand_tags, prewarm):
    """The jobs that end when they have nothing to do, of JOBS (tag: launch list): those that start with a question only, so that the next one
    brings them back, and that Apple's own list lets end. A job that is started early to be there before the first question stays."""
    early = {entry.split('@')[0] for entry in (prewarm or '').split(',')}
    return [tag for tag, job in jobs.items() if tag in demand_tags and tag not in early and job_may_end_idle(job)]


def services_on_demand(args, record, SRC):
    """DisplayHost's environment for the services of iOS that start when an app asks for them (launcher.c linux_display_service_take_in): the table
    of all of the runtime's services and the folder their programs lie in. FROSTLINE_LAZY_SERVICES=0 leaves them out, FROSTLINE_LAZY_TRY=<label,...>
    starts those too that the table keeps back, for a trial (both also as FROSTLINE_CHILD_ENV_...)."""
    if args.runtime_base_layer is None:
        raise RuntimeError('--service-table needs the runtime base layer (the launch lists)')
    source, root = SRC / 'ui-runtime-inputs/service_table.py', os.path.realpath(Path(args.runtime_base_layer) / 'RuntimeRoot')
    table = load('service_table', source).ensure(args.service_table, root, args.runtime_base_layer_receipt)
    env = {'LINUX_DISPLAY_SERVICE_TABLE': '/Volumes/SystemRoot' + os.path.realpath(table['path']), 'LINUX_DISPLAY_SERVICE_ROOT': root,
           'LINUX_DISPLAY_SERVICE_NOT_FOR': ','.join(SERVICES_NOT_FOR)}
    tried = fl_switch('FROSTLINE_LAZY_TRY', '')
    if tried:
        if not re.fullmatch(r'[A-Za-z0-9._,-]{1,4000}', tried):
            raise SystemExit('FROSTLINE_LAZY_TRY takes the labels of services, divided by commas')
        env['LINUX_DISPLAY_SERVICE_TRY'] = tried
    record['services_on_demand'] = dict(table, source_sha256=sha(source), tried=tried,
                                        rule='the first message of the app to one of its names starts a service; the phone\'s own programs start none')
    return env


# Names that a running phone adds by itself: an extension job checks in the services of its bundle (display.c extension-checkin-reserve).
JOB_NAMES_SPARE = 128


def job_name_room(daemons, header):
    """How many MachServices the launch's jobs name, and how many the phone's name table holds (HEADER: the text of
    arm-display/bootstrap_wire.h). A list that does not fit ends the launch here, with the numbers: a phone that came up all the same
    would lack the services that are reserved last, iOS's own view services among them, and nothing would say so."""
    names = {n for e in daemons for f in e.split('|')[1:2] if f.startswith('=') for n in f[1:].split(',') if n}
    most = int(re.search(r'(?m)^#define BOOTSTRAP_RESERVED_MAX (\d+)', header).group(1))
    if len(names) + JOB_NAMES_SPARE > most:
        raise RuntimeError("the phone's services do not fit into its name table: %d jobs name %d services, the table holds %d and %d of them "
                           'stay free for extensions (BOOTSTRAP_RESERVED_MAX, runtime/arm-display/bootstrap_wire.h)'
                           % (len(daemons), len(names), most, JOB_NAMES_SPARE))
    return {'names': len(names), 'table': most}


def fl_switch(name, default='1'):
    """canon4.28: a runner off switch from the runner's env or, on the installed route (launch.py gives run.py a fixed env and
    forwards only the caller's FROSTLINE_CHILD_ENV_<NAME>), from --child-env FROSTLINE_CHILD_ENV_<name>=V; as the C94 switches."""
    if name in os.environ:
        return os.environ[name]
    key, argv = 'FROSTLINE_CHILD_ENV_' + name + '=', sys.argv
    for i, a in enumerate(argv):
        v = a[len('--child-env='):] if a.startswith('--child-env=') else (argv[i + 1] if a == '--child-env' and i + 1 < len(argv) else None)
        if v and v.startswith(key):
            return v[len(key):]
    return default


# lab 3 v176: the idle work's rollback switches, one table.
# Each row: the name, its one rollback value, and the images whose getenv() reads it. Every switch goes into DisplayHost's
# environment under its plain name: DisplayHost reads it there, the launcher snapshots that environment for every daemon, view
# service (for example DocumentManager.Service) and extension job before it unwraps the app-only FROSTLINE_CHILD_ENV_ names, and
# the app child gets the whole environment. So one placement reaches every consumer; an app-only (FROSTLINE_CHILD_ENV_) switch
# would miss the hosted ones. launch.py discovers these names (a module-level *_SWITCHES table) and forwards a caller's plain
# NAME on the installed route; --child-env FROSTLINE_CHILD_ENV_NAME=V works too (fl_switch). Only the rollback value is passed:
# anything else keeps the default. tests/test_switch_forward.py checks that every row reaches every consumer.
ROLLBACK_SWITCHES = (
    ('FROSTLINE_PLAN_POLL', '1', ('DisplayHost',)),   # touch injector: the old 2/8 ms plan-file poll, no watch (#1093)
    ('FROSTLINE_TEXT_POLL', '1', ('app', 'hosted')),   # text-command readers: the old 50 ms poll, no watch (#1094)
    ('FROSTLINE_PACING_QUIET', '0', ('DisplayHost',)),   # genuine CA clock: the every-period still-screen tick (#1095)
    ('FROSTLINE_SCENE_FILE_POLL', '1', ('DisplayHost',)),   # DisplayHost's /frames watch: none (the clock never sleeps) (#1095)
    ('FROSTLINE_CLOCK_GUARD', '0', ('DisplayHost',)),   # DisplayHost: nobody looks after a display clock that lost its next tick
    ('FROSTLINE_CLOCK_TEST', '1', ('DisplayHost',)),   # DisplayHost, for a test on a phone: /frames/clock-test throws one tick of the clock away
    ('FROSTLINE_GLASS_HINT_DIR_CACHE', '0', ('DisplayHost',)),   # glass_ca.c: look up the hint files on every render (#1099)
    ('FROSTLINE_SW_RASTER_WAKE', 'all', ('DisplayHost',)),   # sw-raster pool: wake every helper on every job (#1099)
    ('FROSTLINE_GLASS_HINT_QUIET', '0', ('app', 'hosted')),   # glass hinters (app and view services): the fixed 100 ms tick (#1099)
    ('FROSTLINE_PACING_REST_BEAT_MS', '1000', ('DisplayHost',)),   # genuine CA clock: the 1 s heartbeat on a still screen (#1104)
    ('FROSTLINE_LOG_OBJECTS', '0', ('app', 'hosted', 'service')),   # log_objects.m: one shared object for all categories, as Apple's
    ('FROSTLINE_RUNLOOP_FAIRNESS', '0', ('app', 'hosted')),   # runloop_fairness.m: a busy main run loop is left as Apple wrote it
    ('FROSTLINE_SYMBOL_NAMES', '0', ('app', 'hosted')),   # symbol_names.m: every look reads the names from the disk again
    ('FROSTLINE_TWO_SCREENS_KEYBOARD', '0', ('app', 'hosted')),   # two_screens_keyboard.m: the keyboard of a phone that folds, as UIKit has it with no word from us
    ('FROSTLINE_GRADIENT_SPACE', '0', ('app', 'hosted')),   # gradient_space.m: gradients as the software compositor draws them
    ('FROSTLINE_RB_MIN_SCALE', '0', ('app', 'hosted')),   # rb_shadow_guard.m: every shadow is drawn, however small its shape
    ('FROSTLINE_SW_BENT', '0', ('DisplayHost',)),   # sw_minify.h: content under displacementMap (a glass tab bar's moving drop) is dropped
    ('FROSTLINE_SW_OPACITY_PAIR', '0', ('DisplayHost',)),   # sw_opacity_pair.h: a layer under opacityPair (the pill of a glass tab bar) is dropped
    ('FROSTLINE_CI_CPU_FALLBACK', '0', ('app', 'hosted')),   # ci_context.m: no CIContext without a GPU
    ('FROSTLINE_GL_TEXLIMIT', '0', ('app', 'hosted')),   # gl_texture_limit.m: an OpenGL texture above the limit fails
    ('FROSTLINE_GL_CLIP_EDGE', '0', ('app', 'hosted')),   # gl_clip_edge.m: OpenGL loses a polygon at the edge of the screen
    ('FROSTLINE_TOUCH_BEAT', '0', ('app', 'hosted')),   # touch_beat.h: a tap that a busy app hears late comes and goes in one go
    ('FROSTLINE_AX_TEST_ANSWERS', '0', ('hosted',)),   # ax_test_answers.h: a UI test hears of tabs and hidden buttons as Apple's code has it
    ('DARLING_NETPATH', '0', ('core',)),   # the core's route.c (D406), in every process: the network is the loopback, of no kind
    ('FROSTLINE_WL_PUMP_REST', '0', ('core',)),   # the core's kevent_qos.c (D471): an idle workloop keeps its thread
    ('FROSTLINE_WL_HELPERS', '0', ('core',)),   # the core's kevent_qos.c (D472): a workloop's thread serves no other one
)
# lab 3 v177 (whole-stack review): documented spellings of a rollback value, projected as the row's value. DisplayHost clamps a
# rest beat under 1000 ms to 1000, and the design names 0 as the off value; before, a caller's 0 was dropped on the installed route.
ROLLBACK_ALIASES = {'FROSTLINE_PACING_REST_BEAT_MS': ('0',)}


def project_rollback_switches(get, env, record):
    """Puts each rollback switch the caller set to its rollback value into env (DisplayHost's environment) under its plain name.
    get(name, default) is fl_switch: the runner's environment or the --child-env form. Pure apart from env and record."""
    for name, value, _consumers in ROLLBACK_SWITCHES:
        if get(name, '') in (value,) + ROLLBACK_ALIASES.get(name, ()):
            env[name] = value
            record.setdefault('rollback_switches', {})[name] = value


# darlingserver's own switches with the value it gets when the caller sets none ('' = unset: darlingserver's built-in default).
# B10: DARLING_TIMER_CANCEL_REARM is '1' by default. D254 (series 0235)
# stopped a Mach timer cancel from re-arming the host timerfd; under load a timed wait whose deadline was armed that way never
# returned. MEASURED on a lab, 8 Bark devices, nonstop + burst windows: 4.37.17 stock left 23 devices with the touch
# injector stuck in darlingserver semaphore_timedwait (its nanosleep / usleep, wait_result -1) and 62 checked taps lost;
# the same kit with the re-arm had 0 of 559, as 4.37.16 (0 of 442). D254's queue-lock ordering stays. The caller's
# FROSTLINE_CHILD_ENV_DARLING_TIMER_CANCEL_REARM=0 restores D254's no-re-arm for a device.
DARLINGSERVER_SWITCHES = (
    ('DARLINGSERVER_MEMORY_ENTRY_DEFAULT_SHARE', ''),   # D156/D161
    ('DARLING_EXPORT_STALE_RETIRE', ''),   # D162: 0 turns the export retire off
    ('DARLING_TIMER_CANCEL_REARM', '1'),   # D254: 1 = a timer cancel re-arms the host timer (B10 default), 0 = D254 as cut
    ('DARLINGSERVER_WORKER', ''),   # D460: 1 = a second thread runs the calls that the first receives
    ('DARLINGSERVER_LOOK', ''),   # D460: 0 = the server sleeps at once when no call is there
)


def project_darlingserver_switches(get, env, record):
    """Exports each darlingserver switch (the caller's value, else the table's default) into env, which darlingserver inherits.
    get(name, default) is fl_switch: the runner's environment or the --child-env form. Pure apart from env and record."""
    for name, default in DARLINGSERVER_SWITCHES:
        value = get(name, default)
        if value:
            env[name] = value
            record.setdefault('darlingserver_switches', {})[name] = value


# lab 3 v189 posture P3: the screen this host owns (points; DisplayHost's 402 x 874 iPhone 17 portrait display)
POSTURE_SCREEN_PT = (402, 874)
SCENE_REGIONS_SINCE = (27, 1)   # UIView reservedRegions(kind:) / _UISceneRegion scene settings: iOS 27.1 API generation


def scene_regions_entry(args, runtime_root, env, frames_dir=None, screen=POSTURE_SCREEN_PT, line=None):
    """--posture: how a phone that folds starts, and the record entry (also written to frames/frostline-posture.json). A phone with two
    screens reads LINE (device_profile.posture_line) from frames/posture, which `device posture` writes anew while it runs; on one screen
    `half` is one scene region in FROSTLINE_SCENE_REGIONS. Refuses a runtime older than SCENE_REGIONS_SINCE."""
    try:
        sv = plistlib.loads((Path(runtime_root) / 'System/Library/CoreServices/SystemVersion.plist').read_bytes())
        version = tuple(int(x) for x in str(sv['ProductVersion']).split('.'))
    except (OSError, ValueError, KeyError, TypeError, plistlib.InvalidFileException):
        version = None
    if version is None or version < SCENE_REGIONS_SINCE:
        raise SystemExit('--posture/--scene-regions need an iOS %s+ runtime (scene regions are new in that API generation); this runtime '
                         'is %s' % ('.'.join(map(str, SCENE_REGIONS_SINCE)), '.'.join(map(str, version)) if version else 'unknown'))
    spec = (line.strip().split(' regions=', 1)[1] if line
            else 'division:%g,0,0,%g' % (screen[0] / 2, screen[1]) if args.posture == 'half' else '')
    entry = {'posture': args.posture, 'spec': spec, 'runtime_version': '.'.join(map(str, version)), 'screen_pt': list(screen),
             'setter': '+[_UISceneRegion regionWithIdentifier:referenceFrame:type:active:] -> UIMutableApplicationSceneSettings setSceneRegions:',
             'switch': 'FROSTLINE_SCENE_REGIONS_OFF=1 = off', 'scene_extension': '_UISceneRegionExtension', 'panel_switch': bool(line)}
    if line:
        entry.update(enabled=True, line=line.strip(), live_file='frames/posture')
    elif os.environ.get('FROSTLINE_SCENE_REGIONS_OFF') == '1':
        entry.update(enabled=False, spec='')
    else:
        entry['enabled'] = True
        if spec:
            env['FROSTLINE_SCENE_REGIONS'] = spec
    if frames_dir is not None:
        Path(frames_dir).mkdir(parents=True, exist_ok=True)
        (Path(frames_dir) / 'frostline-posture.json').write_text(json.dumps(entry, sort_keys=True) + '\n')
        if line:
            (Path(frames_dir) / 'posture').write_text(line)
    return entry


def launch_parser(config):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--core-record', type=Path, required=True)
    ap.add_argument('--core-sha256', required=True)
    ap.add_argument('--app-directory', type=Path, required=True)
    ap.add_argument('--device-data', type=Path, help='this device\'s own folder STATE/appdata/<device> (launch.py, from `up`): its '
                    'Indium shader cache')
    ap.add_argument('--run-name', help='the run launch.py made (prepare_run): R/launch/r/NAME and R/control/NAME; required')
    ap.add_argument('--app-receipt-sha256', default=APP_RECEIPT, help='lab 2 wave 1 (P75): the app input receipt digest; default '
                    'the baseline product of the lab. A generic receipt (kind frostline-generic-simulator-app-input, written by '
                    '`frostline up --app`) names any simulator .app by its Info.plist bundle id and executable.')
    ap.add_argument('--runtime-composition', type=Path, help='the composed runtime. Left out for a runtime that brings its own library '
                    'cache, and only for one: it runs from its sealed layer (--runtime-base-layer)')
    ap.add_argument('--runtime-receipt', help='with --runtime-composition: sha256 of DIR/receipt.json')
    ap.add_argument('--runtime-additions', type=Path)
    ap.add_argument('--runtime-additions-receipt')
    ap.add_argument('--runtime-base-layer', type=Path, help='lab 2 wave 1b (P77): a sealed read-only base layer of the genuine 23F77 '
                    'RuntimeRoot (ui-runtime-inputs/base_layer.py); the resource view serves its entries the composed runtime lacks.')
    ap.add_argument('--mc-effective-settings', action='store_true', help='lab 3 0190 (canon4.11 P117): DisplayHost writes '
                    'ManagedConfiguration\'s EffectiveUserSettings.plist once from the genuine framework defaults (arm-display/mc_seed.c; '
                    'what profiled computes with no profile installed). Needs --runtime-base-layer (P116 serves the MC bundle with its '
                    'defaultSettings/defaultRestrictions plists) and --uis-initialization.')
    ap.add_argument('--runtime-base-layer-receipt', help='with --runtime-base-layer: sha256 of DIR/receipt.json')
    ap.add_argument('--dyld-cache-root', type=Path, help='lab 4 L4-0066: protected directory of locally generated simulator '
                    'shared-cache generations (keyed by runtime, resource view, host-support libraries and builder). The app '
                    'child maps an admitted generation; any check that fails launches without a cache.')
    ap.add_argument('--child-env', action='append', default=[], help='lab 4 L4-0066 (diagnostic): FROSTLINE_CHILD_ENV_<NAME>=<value>, '
                    'set as <NAME> in the app child only (launch.py passes the caller\'s FROSTLINE_CHILD_ENV_* variables).')
    ap.add_argument('--dyld-cache-tools', type=Path, help='lab 4 L4-0066: setup-verified runtime tools (cache builder, order files).')
    ap.add_argument('--dyld-cache-generate', action='store_true', help='lab 4 L4-0066: when no generation matches, build '
                    'one in this launch\'s prefix before the provider starts (as `frostline setup` does), then admit it.')
    ap.add_argument('--verdict-cache', type=Path, help='lab 4 L4-0047: protected directory (outside every guest-writable root) '
                    'for persistent content and tree verdicts keyed by kernel file identity (ui-runtime-inputs/verdicts.py)')
    ap.add_argument('--runtime-base-layer-cache', type=Path, help='canon4.8 (P80): directory for the verified base layer and '
                    'its view plan keyed by a full metadata fingerprint (ui-runtime-inputs/base_layer_cache.py)')
    ap.add_argument('--network-state', action='store_true', help='lab 2 t143: the Linux host network state in the simulator configd: '
                    'FrostlineNetState.dylib in the configd_sim job writes en0 (the default-route interface), its IPv4/IPv6, routers '
                    'and DNS servers as SimulatorSupport mirrors a Mac (NWPathMonitor, SCNetworkReachability, dictation see a network); '
                    're-read every FROSTLINE_NETSTATE_POLL_S s (5; 0 = once). Needs --launchd-job(-demand) com.apple.configd_sim.')
    ap.add_argument('--ax-systemwide-server', action='store_true', help='lab 2 C105: UI test runs: a demand job serving the '
                    'system-wide accessibility server (com.apple.iphone.axserver-systemwide, AXRuntime AXSimpleRuntimeManager; '
                    'ax_systemwide.m) and launchd per-pid com.apple.iphone.axserver check-ins/lookups in DisplayHost.')
    ap.add_argument('--notifyd-daemon', action='store_true', help='lab 2 wave 1b (P79): DisplayHost spawns the genuine 23F77 notifyd '
                    '(/usr/sbin/notifyd from the runtime base layer) for com.apple.system.notification_center; needs --runtime-base-layer.')
    ap.add_argument('--bootstrap-unknown-routine-reply', action='store_true', help='lab 3 0181: DisplayHost answers an unknown launchd routine from any client (well-formed xpc pipe request) with launchd\'s error-45 reply instead of ending; daemons already get it.')
    ap.add_argument('--runningboard-stub', action='store_true', help='lab 3 0184: DisplayHost hosts a minimal RunningBoard '
                    'service at com.apple.runningboard (arm-display/runningboard_stub.m; genuine RunningBoardServices coder): '
                    'handshake handle, assertions granted and never expired, own process state running-active and visible. '
                    'Without it every RBS client fails its lookup (UIKit background tasks invalid, CoreData 120 s voucher waits). '
                    'Needs --uis-initialization.')
    ap.add_argument('--frontboard-tolerant-actions', action='store_true', help='lab 3 0191: the FrontBoard host scene keeps the '
                    'workspace connection when the client sends sceneID:didReceiveActions:forExtension: (unhandled actions are '
                    'invalidated, as FrontBoard does) instead of invalidating it, which ends every client scene. Needs --frontboard-host-scene.')
    ap.add_argument('--tccd-stub', action='store_true', help='lab 3 0189: DisplayHost hosts a minimal TCC service at '
                    'com.apple.tccd and com.apple.tccd.system (arm-display/tccd_stub.c; TCC.framework wire protocol): fresh-device '
                    'defaults (kTCCServiceUbiquity/Liverpool allowed, every other service not determined until a prompting request, '
                    'whose answer, denied, holds for the rest of the run). Needs --uis-initialization.')
    ap.add_argument('--first-frame-retry', action='store_true', help='lab 3 0182: a pending hosted first frame (blank readback) is re-attempted every 0.5 s with the same validated scene-layer tuple, up to 124 attempts, so a late first scene still starts the later clock.')
    ap.add_argument('--host-system-cf', action='store_true', help='lab 3 0180: guest /System/Library/Frameworks/CoreFoundation.framework '
                    'is a link to the resource view\'s genuine iOS CoreFoundation bundle. CoreFoundation\'s _copyAppleLocalizations '
                    '(a bundle with _CFBundleUseAppleLocalizations) opens that literal path, which on a Mac simulator is the host\'s '
                    'CoreFoundation bundle; absent, CFBundleCreate returns NULL and CF dereferences it. No file is added.')
    ap.add_argument('--share-sheet-in-process', action='store_true', help='lab 2 share sheet (L2-SS-0002, STOPGAP): the observer clears '
                    'ShareSheet\'s useRemoteUIService (set for hosts without com.apple.sharesheet.allow-custom-view), so UIActivityViewController '
                    'renders its genuine sheet in the app instead of asking for the SharingViewService remote view Frostline does not host '
                    '(linux-ui-observer/share_sheet.m).')
    ap.add_argument('--extension-registry', action='store_true', help='lab 2 share sheet (L2-SS-0003): the observer builds an extension '
                    'registry from bundle contents (app PlugIns/Extensions, runtime system .appex) and answers NSExtension matching without '
                    'extensionkitservice/pkd/lsd, which Frostline does not run (linux-ui-observer/extension_registry.m).')
    ap.add_argument('--sharingd-daemon', action='store_true', help='lab 2 share sheet (L2-SS-0004): DisplayHost spawns the genuine 23F77 '
                    'sharingd (runtime base layer) for its share-sheet MachServices: ShareSheet computes the activity list there '
                    '(SFShareSheetSlotManager -> com.apple.sharing.sharesheet), also for in-process sheets; needs --runtime-base-layer.')
    ap.add_argument('--launchd-job', action='append', default=[], help='lab 2 share sheet (L2-SS-0011): DisplayHost hosts this '
                    'runtime launchd job (repeatable; a LaunchDaemons label) from its own plist: its program and exactly its MachServices '
                    'names (LaunchEvents are not names); needs --runtime-base-layer.')
    ap.add_argument('--lsd-register-app', action='store_true', help='lab 2 L2-LS-0015: register the app bundle with the hosted lsd '
                    '(installer registration, frames/lsregister.stderr).')
    ap.add_argument('--icon-sets', type=Path, help="the account's folder of the runtime's drawn icons (icon_set)")
    ap.add_argument('--draw-question-icons', action='store_true', help="a quiet phone: Apple's own Settings has the icons of the system's "
                    'questions drawn for --icon-sets (questions_look)')
    ap.add_argument('--lsd-system-store', default=None, help='lab 2 L2-LS-0014: cache directory for the seeded LaunchServices system '
                    'store (per runtime base layer receipt + core record).')
    ap.add_argument('--view-ls-bundles', action='store_true', help='lab 2 L2-LS-0019: the resource view makes every directory from a '
                    'LaunchServices system scan root (Applications, CoreServices, ExtensionKit, Frameworks, PrivateFrameworks) down to each '
                    '.app/.appex bundle a real directory, so the genuine lsd can seed its store from the view (selects its own view generation).')
    ap.add_argument('--stable-simulator-root', action='store_true', help='lab 2 L2-LS-0020: SIMULATOR_ROOT/IPHONE_SIMULATOR_ROOT name one '
                    'read-only mount of the generation view that every launch of that generation shares (<namespace>/sr-<key>/p/runtime-resources, '
                    'the shape of a launch prefix, so the view links resolve the same), instead of this launch prefix: LaunchServices stamps its '
                    'store with the simulator root path, so lsd, its clients and later launches must see one path. Needs the view cache.')
    ap.add_argument('--bluetooth-service', action='store_true', help='steal-shims: Bluetooth LE for apps: FrostlineBluetooth (runtime/linux-bluetooth) '
                    'as a demand job serving com.apple.server.bluetooth.le.att.xpc; `device bluetooth` sets its radio through /frames')
    ap.add_argument('--launchd-demand-start', action='store_true', help='lab 2 C16: launchd on-demand start. A --launchd-job whose '
                    'plist sets neither RunAtLoad nor KeepAlive is not spawned at launch: its MachServices are reserved and the first '
                    'lookup of one starts it (launchd semantics); jobs with RunAtLoad/KeepAlive start at launch as before.')
    ap.add_argument('--service-table', type=Path, metavar='DIR', help='every service of the runtime that an app may ask for: DisplayHost gets the table '
                    'of them (ui-runtime-inputs/service_table.py, kept in DIR, which no app can write) and starts the one whose name an app asks for, at '
                    'its first message (launcher.c linux_display_service_take_in)')
    ap.add_argument('--framework-xpc-service', action='append', default=[], metavar='XPC', help='lab 2 C53: host a framework XPC '
                    'service of the runtime (path of the .xpc bundle from the runtime root, e.g. /System/Library/Frameworks/Speech.framework/'
                    'XPCServices/localspeechrecognition.xpc) as a demand job with the XPC-service role library, as C17 hosts extensionkitservice; '
                    'the service name and program come from the bundle\'s own Info.plist. Repeatable. Needs --runtime-base-layer.')
    ap.add_argument('--extensionkit-service', action='store_true', help='lab 2 C17 (port of lab 4 L4-0025/0033): DisplayHost hosts '
                    'the genuine ExtensionFoundation extensionkitservice (ExtensionKit discovery, com.apple.extensionkitservice) as a demand '
                    'job with the XPC-service role library (linux-xpc-service/xpc_service_role.m). Replaces the extension-registry STOPGAP '
                    '(--extension-registry is then off). Needs --runtime-base-layer; discovery reads the hosted LaunchServices database.')
    ap.add_argument('--simulated-location', default=None, help='lab 2 C50: LAT,LON. The simulated location CoreSimulator gives a '
                    'simulator (Features > Location, simctl location): a provider helper (bin/frostline-locationsim) hands the hosted '
                    'locationd this fix through CoreLocation\'s CLSimulationManager, started with locationd each time it is spawned '
                    '(LINUX_DISPLAY_JOB_COMPANIONS). Needs --launchd-job com.apple.locationd.')
    ap.add_argument('--launchd-demand-job', action='append', default=[], help='lab 2 C16: a further runtime launchd job (label) hosted '
                    'on demand only (as --launchd-job, always demand-started regardless of --launchd-demand-start).')
    ap.add_argument('--launchd-job-prewarm', default=None, help='lab 2 C44: comma list tag@0 (start at arming) / tag@+N (N ms after '
                    'the app launch begins) of demand jobs started without waiting for their first lookup (launchd semantics unchanged).')
    ap.add_argument('--device-setting', action='append', default=[], metavar='NAME=on|off',
                    help='lab 2 C188: a device setting from DEVICE_SETTINGS (reducemotion, nonblinkingcursor, autocorrect, prediction), '
                    'written to the device preferences and kept there for later launches; unset = unchanged.')
    ap.add_argument('--location-prewarm', action='store_true', help='lab 2 t150: start locationd at arming for an app that declares a '
                    'location usage description (the C50 prewarm; without it locationd starts on the first lookup of its names).')
    ap.add_argument('--audio-server', action='store_true', help='lab 2 C78 (experiment): DisplayHost serves com.apple.audio.audiohald '
                    '(arm-display/audio_server.c): one output and one input device, IO cycles on a monotonic clock; output goes to a '
                    'null sink unless the device capture is on')
    ap.add_argument('--device-identifiers', type=Path, default=None, help='lab 2 C61: directory of this device\'s identifier seed '
                    '(LaunchServices\' identifierForVendor service in DisplayHost; created once)')
    ap.add_argument('--view-services', action='store_true', help='lab 2 C59: the runtime view-service apps (SBMachServices '
                    'com.apple.uikit.viewservice.*) as demand jobs')
    ap.add_argument('--system-sheet', action='append', default=[], metavar='LABEL', help='one of iOS\'s own sheets (Face ID\'s: '
                    'com.apple.LocalAuthenticationUIService): the runtime\'s LaunchAngels job of this label, started by the first question for it '
                    'and given a place above the app (arm-display/system_sheet.h); or /Applications/<name>.app, a sheet that is an app of iOS\'s. A label that this runtime does not have is left out and '
                    'recorded. Repeatable. Needs --view-services.')
    ap.add_argument('--daemon-logs', default=None, help='lab 2 L2-SS-0012 (diagnostic): comma list of daemon tags whose os_log is '
                    'mirrored to frames/<tag>.stderr (OS_ACTIVITY_DT_MODE).')
    ap.add_argument('--daemon-debug-logs', default=None, help='lab 2 t50 (diagnostic): comma list of --daemon-logs tags that also log '
                    'info and debug messages (OS_ACTIVITY_MODE=debug in that daemon only).')
    ap.add_argument('--cfprefsd-daemon', action='store_true', help='lab 4 L4-0005: DisplayHost spawns the genuine 23F77 cfprefsd '
                    '(/usr/sbin/cfprefsd daemon, runtime base layer) for com.apple.cfprefsd.daemon{,.system}; the app child and '
                    'its children leave CoreFoundation direct mode (__CFPREFERENCES_AVOID_DAEMON) and share it. Needs --runtime-base-layer.')
    ap.add_argument('--webkit-bridge', action='store_true', help='lab 4 L4-0003: compile linux-webkit-bridge/webkit_bridge.m '
                    'into /bin/FrostlineWebKitBridge.dylib and insert it into the app child: BrowserEngineKit helper launches become '
                    'Darling children with a private bootstrap name (provider L4-0002), WKWebView software-rendering defaults.')
    ap.add_argument('--app-group-containers', action='store_true', help='lab 2 wave 1b (P78): the observer answers app group '
                    'container lookups (no containermanagerd) with $HOME/Library/Group Containers/<id> (linux-ui-observer/app_groups.m).')
    ap.add_argument('--seconds', type=int, default=30)
    if config.xctest:
        ap.add_argument('--xct', type=Path, help='canon4.9 frostline test xctest: XCTest run config (JSON)')
    ap.add_argument('--diag-verbs', action='store_true', help='canon4.10 P108: enable the observer diagnostic text verbs (objc); off in product launches')
    ap.add_argument('--no-keyboard-hosting', action='store_true', help='canon4.10 P106: DisplayHost does not composite the app keyboard '
                    'window context (P98) at the keyboard placeholder layer (FROSTLINE_KEYBOARD_HOSTING=0)')
    ap.add_argument('--prebuilt-record', type=Path, help='canon4.10 P99: store every toolchain step (clang/ld) with its outputs '
                    'under DIR, keyed by its normalised argv and the hashes of the sources it read (lab side of a kit build)')
    ap.add_argument('--prebuilt-label', default='', help='canon4.11 P118: with --prebuilt-record: the variant label recorded on each '
                    'entry (launch.py: the variant tokens, "default" for none); the kit build checks every documented label is covered.')
    ap.add_argument('--prebuilt-store', type=Path, help='canon4.10 P99: replay toolchain steps from a kit prebuilt store; a step '
                    'with no entry fails (no toolchain or SDK is needed or used on an installed box)')
    ap.add_argument('--system-alert-policy', choices=['interactive', 'allow', 'deny', 'default', 'alternate', 'other'], default='interactive',
                    help='lab 2 C47: system alerts (com.apple.SBUserNotification, e.g. permission prompts) wait for a tap (interactive, '
                    'default) or are answered at once (CI): allow = the positive button, deny = the refusal, or a raw button')
    ap.add_argument('--software-keyboard', action='store_true', help='canon4.9 P85: do not raise UIKit hardware-keyboard mode on the '
                    'first text-field focus (LINUX_UI_OBSERVER_HW_KEYBOARD unset), so UIKit may host the software keyboard')
    ap.add_argument('--rnskia-include', type=Path, help='With --ui-observer: directory holding the app build\'s exact '
                    'Skia view module cpp/skia headers (include/ and modules/). LinuxUIObserver.dylib then carries the '
                    'throttled CPU raster canvas provider (skia_raster_bg.mm) instead of the blank skia_fallback.m.')
    if config.census_source is not None:
        ap.add_argument('--lab-census', action='store_true',
                        help='canon3 lab validation only: link the read-only task_threads census (60 s).')
    ap.add_argument('--trustd-daemon', action='store_true', help='Run the genuine simulator trustd as a DisplayHost-owned '
                    'launchd-style daemon (needs --software-display and runtime additions carrying usr/libexec/trustd, its '
                    'LaunchDaemons plist and Certificates.bundle). Required for TLS trust evaluation.')
    ap.add_argument('--diagnosticd-stub', action='store_true', help='canon4.2 (lab 3 0125): DisplayHost owns com.apple.diagnosticd '
                    'and drains libtrace\'s one-way stream messages (needs --securityd-daemon).')
    ap.add_argument('--darlingserver-zerocopy', action='store_true', help='lab 2 C36: darlingserver moves large out-of-line regions as '
                    'copy-on-write mappings of sealed memfds (<prefix>/private/var/run/frostline-dserver-zerocopy)')
    ap.add_argument('--frame-timing', action='store_true', help='canon4.2 (lab 3 0131): one frostline-frame-timing stderr line per '
                    'hosted render (flush/synchronize/render/pack/copy, CLOCK_MONOTONIC ns; at most 8192).')
    ap.add_argument('--frame-pacing', choices=('off', 'diag', 'damage'), default='off', help='lab 4 L4-0027: damage = the hosted clock runs at --frame-pacing-hz and a tick renders only when a hosted or host CA context has a new changed seed, the last frame changed, or 1 s passed; diag = the canon clock plus once-a-second frostline-pacing stats.')
    ap.add_argument('--frame-pacing-hz', type=float, default=60.0, help='lab 4 L4-0027: display refresh for --frame-pacing damage (8-120 Hz).')
    ap.add_argument('--screen-scale', type=int, choices=(1, 2, 3), default=1, help='lab 3 v126: the scale apps see (UIScreen.scale, '
                    'MobileGestalt main-screen-scale, the CA display mode: 402N x 874N px). DisplayHost\'s framebuffer, recordings, '
                    'screenshots, taps and the ui-tree stay 402 x 874 at 1x. Needs --genuine-ca-server for N > 1. launch.py decides it.')
    ap.add_argument('--frame-step-ready', action='store_true', help='lab 3 v180 Wave 2A: DisplayHost can render deterministic '
                    'frame steps (FRAMES/display.step) for a frame-step take requested on the live time page; needs --time-scale-live')
    ap.add_argument('--frame-step-auto', action='store_true', help='live frame step: --frame-step-ready and --time-scale-live when this '
                    'launch can have them (frame_step_auto_refusal), else a plain device whose CONTROL/frostline-frame-step.off.json says '
                    'why; launch.py passes it unless the box says off or the variant says framestep (strict) or noframestep')
    ap.add_argument('--frame-step-box-off', action='store_true', help='the box has frame stepping off: a plain device whose '
                    'CONTROL/frostline-frame-step.off.json says so')
    ap.add_argument('--time-scale-live', action='store_true', help='lab 3 v152 D251: the device time scale can change while it runs '
                    '(R/control/<run>/frostline-time-scale-<n>.req, host-owned); --time-scale is the starting scale, 1 allowed')
    ap.add_argument('--time-scale', type=int, default=1, help='lab 3 v61 L3-0331: device time scale N (2..1000): every clock of the '
                    'device (the app, its daemons, DisplayHost, darlingserver) runs at 1/N from one epoch; 1 = real time.')
    ap.add_argument('--daemon-dyld-cache', action='store_true', help='lab 4 L4-0074: when a simulator shared cache is admitted '
                    '(L4-0066), the DisplayHost-owned daemons map it too (LINUX_DAEMON_DYLD_CACHE=1); DisplayHost itself does not.')
    ap.add_argument('--displayhost-dyld-cache', action='store_true', help='lab 2 t176 (launch.py passes it by default since '
                    '4.38.1; token nodhcache or FROSTLINE_DISPLAYHOST_CACHE=0 turns it off): DisplayHost itself (its bootstrap parent and provider) maps the admitted simulator '
                    'shared cache too, when ui-runtime-inputs/dh_cache_pins.py proves every DisplayHost pin on the cache files for this '
                    'runtime; any mismatch keeps DisplayHost uncached (result.json displayhost_cache; state uncached-retry when launcher.c dropped it at run time, refused when it ended there).')
    ap.add_argument('--no-displayhost-dyld-cache', action='store_true', help='lab 2 t176 (token nodhcache, or '
                    'FROSTLINE_DISPLAYHOST_CACHE=0): DisplayHost loads its images uncached (wins over --displayhost-dyld-cache).')
    ap.add_argument('--full-record', action='store_true', help='lab 4 L4-0129 (diagnostic; token fullrecord): result.json keeps the '
                    'resource view\'s and runtime additions\' per-entry lists (about 17 MB, rewritten at every record save) as before; '
                    'default: each list over 64 entries is replaced by its count.')
    ap.add_argument('--frame-clock-probe', action='store_true', help='lab 4 L4-0077 (diagnostic): with --ui-observer, the observer adds '
                    'a CADisplayLink and a main run-loop observer and logs the app frame clock (linux-ui-observer/frame_clock_probe.m).')
    ap.add_argument('--sw-sdf-memo', action='store_true', help='lab 4 L4-0071: DisplayHost memoizes QuartzCore\'s pure software SDF '
                    'span samplers (rect, supercircle) by their complete input bytes; hits copy the identical stored words (FROSTLINE_SW_SDF_MEMO).')
    ap.add_argument('--sw-raster', choices=('off', 'pool'), default='off', help='lab 4 L4-0071: DisplayHost runs QuartzCore\'s '
                    'software rasterizer band applies (CA::OGL::SW::draw_polygon, one pinned call site) on a persistent spin-then-sleep '
                    'pool sized to the launch CPU list instead of Darling-emulated libdispatch workqueue wakes (FROSTLINE_SW_RASTER).')
    ap.add_argument('--cpu-budget', type=int, default=0, help='lab 4 L4-0099: size DisplayHost\'s raster pool (and any other pool '
                    'the runner sizes to the CPU list) to this many CPUs instead of the CPU list\'s size (0 = the list size). A concurrent '
                    'device\'s fair share of the host (frostline up --cpus auto) while it keeps the whole CPU list for scheduling.')
    ap.add_argument('--securityd-init-guard', action='store_true', help='canon4.3 (lab 3 verdict16): securityd alone also loads '
                    'the runtime-additions dylib /usr/lib/libFrostlineSecuritydInitGuard.dylib (CKSyncEngine SQLite BUSY init retry).')
    ap.add_argument('--cpu-list', type=cpu_list_arg, default=None, help='canon4.3 (lab 3 verdict16 0132) taskset CPU list of LIMITS '
                    'and APP_LIMITS; canon4.11 P118 (fresh-VM K2): any list of allowed CPUs (launch.py passes the host app set, '
                    'e.g. 1,2,3 on 4 CPUs); default = this process\'s allowed CPUs.')
    ap.add_argument('--user-interface-style', choices=('light', 'dark'), help='lab 2 glass phase K (P80): the FrontBoard host grants '
                    'the app scene this appearance (UIMutableApplicationSceneSettings setUserInterfaceStyle:, as SpringBoard does for '
                    '`simctl ui appearance`; FROSTLINE_SCENE_USER_INTERFACE_STYLE). Default: none set (UIKit\'s own default, light).')
    ap.add_argument('--app-argument', action='append', default=[], help='lab 2 glass phase K (P80): one more command-line argument '
                    'for the app (repeatable; appended after the launch arguments, as `simctl launch <dev> <id> ARGS`).')
    ap.add_argument('--status-bar-time', help='lab 2 glass phase K (P80): a fixed status-bar time '
                    '(LINUX_UI_OBSERVER_STATUS_BAR_TIME), as `simctl status_bar override --time`.')
    ap.add_argument('--posture', choices=('closed', 'half', 'open'), default=None, help='how a phone that folds starts: on a device '
                    'type with two screens the posture its profile describes (screen, hinge, regions), on one screen half = one division region along '
                    'the vertical centre line, closed/open = no region. iOS 27.1+ only. `device posture` folds a running phone with two screens.')
    ap.add_argument('--uitarget-indium-metal', action='store_true', help='lab 2 C180: the UI test\'s app under test (the uitarget '
                    'UIKitApplication job, launcher.c) loads the Indium Metal layer, as that app launched normally would (launch.py '
                    'applies the layer rule to the target\'s own images). The XCTest runner (the app child) is unchanged.')
    ap.add_argument('--daemon-indium-cache', help='SEC-3490 F1: DEVICE_DATA/.frostline-indium-daemon (launch.py makes it), the Metal '
                    'daemons\' shader cache: written by the device host only, never by an app generation')
    ap.add_argument('--daemon-indium-metal', default=None, help='comma list of hosted daemon tags (launch.py METAL_DAEMONS) that load '
                    'the Indium Metal layer for the runtime\'s own frameworks (launcher.c, spawn_env.h denv_daemon_indium).')
    ap.add_argument('--msl-cache', help='lab 3 v46 L3-0268: the flmslc cache ($FROSTLINE_STATE/flmsl/<receipt>, host space that '
                    'launch.py made and whose MSL source compiler it runs) for -[MTLDevice newLibraryWithSource:] with indiummetal '
                    'or webgl (WebKit\'s GPU helper, through the WebGL receipt); the device may write only its req/ folder '
                    '(msl_request_folder) and reads results there.')
    ap.add_argument('--indium-metal', action='store_true', help='lab 3 0249 (EXPERIMENTAL, opt-in): the app child also loads '
                    'the runtime-additions Indium Metal layer (/usr/lib/libFrostlineIndiumMetal.dylib) with the Vulkan loader, '
                    'lavapipe and its manifest from /usr/lib/frostline-vulkan; refused when the kit does not provision them.')
    ap.add_argument('--webgl', action='store_true', help='webgl lane (opt-in): WKWebView WebGL. WebKit\'s GPU helper loads the '
                    'Indium Metal layer, which gives its device to WebCore and ANGLE only; the WebKit bridge takes the decision '
                    'and paths from a receipt in the run\'s control folder (webgl_setup); refused when the kit does not provision '
                    'the layer.')
    ap.add_argument('--status-bar-host', action='store_true', help='canon4.4: cellular, wifi and battery come '
                    'from this Linux host (frames/frostline-status-bar.json, re-read each minute) instead of UIKit\'s demo values.')
    ap.add_argument('--compile-cache', type=Path, help='canon4.5: content-addressed cache directory for the UI compile steps '
                    '(key: argv + compiler sha256; hit: every -MD input and the object re-hashed); objects are compiled with '
                    '-fdebug-compilation-dir so they do not embed the per-launch working directory.')
    ap.add_argument('--relaunch-keep-server', action='store_true', help='canon4.7: with --relaunch-requests, keep one '
                    'darlingserver across relaunch generations (only the DisplayHost chain restarts).')
    ap.add_argument('--no-park', action='store_true', help='variant nopark: the runner never parks into the Go worker')
    ap.add_argument('--guest-root', action='store_true', help='D355 off switch: guest processes keep uid 0, not 501/20')
    ap.add_argument('--relaunch-requests', action='store_true', help='canon4.6: native app relaunch inside one launch. darlingserver, '
                    'the DNS-SD daemon and this runner stay up; a frostline-relaunch-<n>.req file in R/control/<run>/ (the agent CLI) kills the '
                    'app child by its exact PID, and once its DisplayHost chain has exited the same DisplayHost argv is started again '
                    '(fresh frames/, the previous one kept as frames.g<N>; the app data container is kept, as on a device).')
    ap.add_argument('--device-host', action='store_true', help='lab 2 C55: with --relaunch-requests --relaunch-keep-server, one '
                    'device host keeps the device jobs (DEVICE_HOST_TAGS) and the bootstrap registry for every generation; each '
                    'generation starts only its own DisplayHost chain, app and per-app jobs.')
    ap.add_argument('--standby-claim', action='store_true', help='lab 3 v193 (Wave 2C): a warm-pool standby. With --device-host, '
                    'boot the device (kept darlingserver, device host and its jobs), write CONTROL/standby.ready and start generation 1 '
                    'only for the app a frostline up --warm claim names (CONTROL/frostline-claim.req; one claim per launch)')
    ap.add_argument('--launch-secrets', type=Path, help='canon4.26 goal 2: a 0600 JSON file {"env": {VAR: value}, "args": [..]} '
                    'from `frostline up --secrets`: read once and deleted; the values go to the app (environment, arguments) and are '
                    'replaced by <secret:NAME> in result.json')
    ap.add_argument('--standby-secrets', type=Path, help='with --standby-claim: this phone\'s own folder, empty until a claim says that its '
                    'app has secrets; then launch.json in it is read and deleted as --launch-secrets is')
    ap.add_argument('--app-data-store', type=Path, help='canon4.25 goal 1: the app\'s saved data on this device (<store>/home): '
                    'copied into the application home after the launch seeds it; frostline\'s run.sh saves the home back there when '
                    'the launch ends (PREFIX/.frostline-appdata.json says whether it may)')
    ap.add_argument('--standby-store', type=Path, help='with --standby-claim: the saved data of the app that the warm phone is most likely claimed '
                    'for (as --app-data-store, but nothing is ever saved there before a claim names it): the phone starts with it (standby_home_start)')
    ap.add_argument('--geo-cache-dir', type=Path, help='lab 2 t147: the app\'s own GEO cache directory (geod\'s GeoServices '
                    'cache and trustd\'s valid database, kept in the app\'s saved-data store): seeds a home without one, refreshed '
                    'from a newer one')
    ap.add_argument('--map-store', type=Path, help='the maps this machine keeps for every phone, read only (tools/frostline_map_store.py): '
                    'a home gets them before the app\'s own')
    ap.add_argument('--map-fill', action='store_true', help='with --standby-claim: a phone without an app that fetches those maps into '
                    '--geo-cache-dir (map_fill)')
    ap.add_argument('--trust-roots', type=Path, help='lab 4 L4-0123: seed the device user trust store from the root certificates '
                    '(*.der) in this directory (frostline device trust)')
    ap.add_argument('--securityd-daemon', action='store_true', help='Run the genuine simulator securityd as a DisplayHost-owned '
                    'daemon (needs --software-display and runtime additions carrying usr/libexec/securityd and TrustedPeers.framework).')
    ap.add_argument('--software-display', action='store_true', help='Start an explicit experimental software-display provider and an app child; use a read-only view of the bound app input.')
    ap.add_argument('--uis-initialization', action='store_true', help='Provide bounded owned-child initialization configuration through the genuine anonymous BoardServices listener/coder and UIKitServices context objects; grants no UI/input/foreground qualification.')
    ap.add_argument('--genuine-ca-server', action='store_true', help='With --frontboard-host-scene: the provider starts QuartzCore\'s genuine render server and virtual display and publishes its right as com.apple.CARenderServer; the app stays remote. No attachment/presentation.')
    ap.add_argument('--first-hosted-frame', action='store_true', help='Default-off: with --genuine-ca-server the owner supplies its real framebuffer lease and the host offers one authenticated single-CA-layer diff (same-tuple later diffs only after a blank/unchanged readback) to the reviewed first-hosted-frame API. Transport refusal stays ENOTSUP; no attachment/presentation claim.')
    ap.add_argument('--late-hosted-frames', action='store_true', help='Default-off, with --first-hosted-frame and --seconds 600: after the first copy keep applying authenticated genuine diffs and take at most three diagnostic readbacks of the latest settings at 300/420/540 s via the reviewed later-frame API. Not continuous presentation or input.')
    ap.add_argument('--follow-hosted-scene', action='store_true', help='Default-off, with --late-hosted-frames: keep applying every authenticated genuine diff after the first copy and let each of the same three clocks sample the LATEST genuine scene (one CA-context layer renders via the reviewed current-scene API; 0 or other shapes are recorded no-render periods). Not continuous presentation or input.')
    ap.add_argument('--bootstrap-evidence-files', type=bootstrap_evidence_files, default=BOOTSTRAP_EVIDENCE_DEFAULT, help='Diagnostic storage bound for the software display: keep raw bytes of only the first N (1..16384) bootstrap requests. Every request is still decoded, answered and logged; the request bound, unsupported-framing and UIS audit files are unchanged. Default 16384 compiles display.c unchanged.')
    ap.add_argument('--compose-hosted-scene', action='store_true', help='Default-off, with --follow-hosted-scene (so --late-hosted-frames, --first-hosted-frame, --genuine-ca-server and --seconds 600): NEW owned_portrait_identity_v1 policy; orientation 1 set before the immutable scene binding; each of the same three clocks composes the complete ordered (<=8) layer set under the 25s watchdog through the C snapshot authority. No SpringBoard parity, presentation, ACK or input claim.')
    ap.add_argument('--accessibility-runtime', action='store_true', help='canon4.12 (lab 3 0200): the observer enables the app\'s '
                    'accessibility runtime before UIKit initializes (richer ui-tree for SwiftUI apps; costs launch time: +6-8 s ui-ready on '
                    'Ice Cubes, MEASURED). The default mode starts it right after the first frame (accessibility_seed).')
    ap.add_argument('--no-lazy-accessibility-runtime', action='store_true', help='lab 4 L4-0130 (token noaxlazy): without '
                    '--accessibility-runtime the observer switches the AX runtime on at the first ui-tree read; this '
                    'keeps it off, as before L4-0130 (a device an earlier launch switched on keeps that).')
    ap.add_argument('--lazy-accessibility-bundles', action='store_true', help='lab 4 L4-0130 (token axlazy): the lazy AX runtime '
                    'also runs UIKit\'s accessibility initialization at the first ui-tree read (loads the AccessibilityBundles). lab 4 '
                    'L4-0132: the default; since ax-launch-cost it starts right after the first frame, its image loads off the main thread.')
    ap.add_argument('--early-hosted-frame-clocks', action='store_true', help='Default-off diagnostic timing plan: with --compose-hosted-scene, sample at 200/300/420 seconds after the first copy instead of 300/420/540. Same three samples, copy checks and 600-second bound; no additional UI/input credit.')
    ap.add_argument('--hid-delivery-transport-refusal', action='store_true', help='Default-off, <=90s genuine BS HID lane (600s only with explicit --late-hosted-frames); actual Observer subscription and pending deferring store only, other Manager operations/chains refused, no HID delivery.')
    ap.add_argument('--hid-tolerant-connections', action='store_true', help='lab 3 0177: build the UIS listener and HID Manager/Observer with CV_HID_TOLERANT: '
                    'never invalidate a BKS HID connection (oneway submits it cannot apply are dropped, queries answer empty, extra or unleased '
                    'connections get an inert target), as backboardd serves every client. Requires --hid-delivery-transport-refusal.')
    ap.add_argument('--bks-keyboard-service', action='store_true', help='Default-off: same HID root BKKeyboardService with owned zero-source registry and per-peer boolean subscription; requires --hid-delivery-transport-refusal, no input/UI credit.')
    ap.add_argument('--iohid-transport', action='store_true', help='Default-off: with --genuine-ca-server the provider owns com.apple.iohideventsystem (arm-iohid-transport): audited open, virtual digitizer and keyboard discovery/property RPCs, shared queue, lifecycle, and the touch/key input-plan injector (/frames/frostline-input-plan-<n>.bin). Input/UI credit still requires downstream receipts.')
    ap.add_argument('--frontboard-host-scene', action='store_true', help='Opt-in same-domain legacy scene host with real provider lease; first-diff diagnostics only, no attachment/presentation.')
    ap.add_argument('--ui-observer', action='store_true', help='Inject an owned diagnostic dylib into the app child to capture existing windows; grants no input or app pass.')
    ap.add_argument('--late-ui-observer', action='store_true', help='Diagnostic only: add existing-window samples at 300,420,540s; requires --ui-observer and --seconds 600.')
    ap.add_argument('--trace-native-events', action='store_true', help='Record genuine refused kevent calls; forwards original arguments and returns.')
    ap.add_argument('--font-input', type=Path)
    ap.add_argument('--font-receipt')
    ap.add_argument('--extra-font-input', type=Path, help='Pinned genuine Helvetica and LastResort fonts; additive resource view only.')
    ap.add_argument('--extra-font-receipt')
    ap.add_argument('--glyph-input', type=Path, help='Pinned genuine CoreGlyphs resource bundle; additive resource view only.')
    ap.add_argument('--glyph-receipt')
    ap.add_argument('--icu-input', type=Path, help='Pinned genuine ICU data files libicucore opens under the simulator root; additive resource view only.')
    ap.add_argument('--icu-receipt')
    ap.add_argument('--textinputui-input', type=Path, help='Default-off exact pinned TextInputUI bundle copy; requires the font resource view and ICU copy mode.')
    ap.add_argument('--textinputui-receipt')
    ap.add_argument('--language', help='Explicit standard AppleLanguages launch preference, paired with --locale.')
    ap.add_argument('--locale', help='Explicit standard AppleLocale launch preference, paired with --language.')
    ap.add_argument('--device-language', help='lab 4 t92: the device language (global AppleLanguages, e.g. en-US), written to the '
                    'device user\'s .GlobalPreferences when it has none (as a new simulator device); paired with --device-locale.')
    ap.add_argument('--device-locale', help='lab 4 t92: the device region format (global AppleLocale, e.g. en_US); paired with --device-language.')
    ap.add_argument('--device-locale-force', action='store_true', help='lab 4 t92: write --device-language/--device-locale even when '
                    'the device already has a language (frostline up --language/--locale; Settings > Language & Region otherwise).')
    ap.add_argument('--start-date', type=int, help='the second since 1970 at which the calendar of the device starts (frostline up --date): '
                    'its CLOCK_REALTIME runs on from there, its CLOCK_MONOTONIC and Mach time are as ever. Needs the time page')
    ap.add_argument('--device-timezone', help='lab 5 r11: the device time zone (a name of the host zone database, e.g. '
                    'America/New_York): /etc/localtime and /usr/share/zoneinfo in the device, where an Apple simulator device '
                    'reads its Mac\'s zone. Absent: no zone files, the device is on UTC.')
    ap.add_argument('--dns-sd-build', type=Path, help='Fresh, empty short-namespace genuine OSS mDNSResponder build; the app prefix is created in that namespace and the daemon serves it for this launch only.')
    ap.add_argument('--dns-sd-sha256')
    ap.add_argument('--dns-sd-serve', type=Path, help='Pinned owned arm-dnssd/serve.py lifecycle wrapper.')
    ap.add_argument('--dns-sd-serve-sha256')
    ap.add_argument('--device-profile', type=Path, help='device-sizes step 1: the device profile (canon/stack/devices/<id>.json; '
                    'launch.py passes it): screen size, safe area, island, corner radius, status bar and the device identity '
                    'apps see. Without it the device is the iPhone 17 class screen (402 x 874 pt), as before.')
    ap.add_argument('--dev-overlay-snapshot', type=Path, help=argparse.SUPPRESS)
    # The main lab's frozen launcher chain (launch-observed-app5-3.py) still passes these; nothing reads them: the incremental
    # record kind they admitted is refused, and the chain's fastloop core is checked by its own receipt.
    ap.add_argument('--incremental-admission', type=Path, help=argparse.SUPPRESS)
    ap.add_argument('--incremental-admission-sha256', help=argparse.SUPPRESS)
    return ap




def parse_launch_secrets(body):
    """the runner's view of the launch secrets file. A value under 4 characters is not replaced in the record's text (it would
    hit unrelated text); the arguments it is passed as are recorded by position instead (secret_args), so no secret value of
    any length reaches the record."""
    positions = body.get('secret_args') if isinstance(body.get('secret_args'), dict) else {}
    return {'env': {str(k): str(v) for k, v in (body.get('env') or {}).items()},
            'args': [str(x) for x in body['args']] if isinstance(body.get('args'), list) else None,
            'redact': sorted(((str(n), str(v)) for n, v in (body.get('redact') or {}).items() if len(str(v)) >= 4),
                             key=lambda nv: -len(nv[1])),
            'secret_args': {int(i): str(n) for i, n in positions.items() if str(i).isdigit()},
            'net_fakes': body['net_fakes'] if isinstance(body.get('net_fakes'), str) else None}


LAUNCH_SECRETS_BYTES = 64 << 20   # no start comes near it: launcher.c takes 2 MiB of values


def read_launch_secrets(path):
    """the launch's payload, read once: its file goes, whatever it held. The folder of a waiting phone is open to the phone's processes, which
    run already, so the file is looked at through its descriptor before a byte of it is used: a regular file of this account that nobody else
    may read, never through a link, and a pipe keeps nobody waiting. ValueError or OSError, whose words name no content."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(fd, 'rb') as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
                raise ValueError('the launch secrets must be our own regular file, mode 0600')
            text = f.read(LAUNCH_SECRETS_BYTES + 1)
        if len(text) > LAUNCH_SECRETS_BYTES:
            raise ValueError('the launch secrets are longer than %d bytes' % LAUNCH_SECRETS_BYTES)
        return json.loads(text)
    finally:
        with contextlib.suppress(OSError):
            path.unlink()


def claim_launch_secrets(args, body, launch_secrets, record):
    """the --secret-env values of the `up` that has claimed this waiting phone, into LAUNCH_SECRETS as it stands: the record's writer and
    the parking hold that very table. This process writes no core file from here on, and the launcher gives them up before it reads the
    values (secret_env_file.h): the call filter lets a process set limits for itself only. A claim with secrets whose file is not there
    ends the launch: never the app without them."""
    if not body.get('secrets'):
        return
    if args.standby_secrets is None:
        raise RuntimeError('the claim has launch secrets and this phone was started without a folder for them')
    try:
        given = read_launch_secrets(args.standby_secrets / 'launch.json')
    except (OSError, ValueError) as error:   # its words could quote the file
        raise RuntimeError('the launch secrets of the claim are gone (%s); the app was not started without them'
                           % type(error).__name__) from None
    taken = parse_launch_secrets(given)
    if taken['args'] is not None or not taken['env']:
        raise RuntimeError('a claim carries --secret-env values only')
    check_secret_env_names(taken)
    launch_secrets.update(taken, net_fakes=None)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    record['launch_secrets'] = dict(launch_secrets_summary(given, launch_secrets), core_limit=0)


def launch_secrets_summary(body, launch_secrets):
    return {'env': sorted(launch_secrets['env']), 'args': len(launch_secrets['args'] or []),
            'names': sorted(str(n) for n in (body.get('redact') or {}))}


def secret_argv_mask(argv, app_arguments, launch_secrets):
    """{index in argv: secret name} for the secret arguments of the launch command line (REVIEW-1579-r1 B1). The app's
    arguments are a contiguous run of argv (plain, guarded and gdb launches alike); every copy of that run is masked. If
    none is found, every element equal to a secret value is masked instead."""
    marks = launch_secrets.get('secret_args') or {}
    if not marks:
        return {}
    offset = launch_secrets.get('app_offset') or 0
    n = len(app_arguments)
    mask, start = {}, 0
    while n and start <= len(argv) - n:   # every copy of the app's arguments (REVIEW-1579r2: never only the last)
        if argv[start:start + n] == app_arguments:
            mask.update({start + offset + i: name for i, name in marks.items()})
            start += n
        else:
            start += 1
    if mask:
        return mask
    values = dict((launch_secrets['args'][i], name) for i, name in marks.items() if i < len(launch_secrets['args'] or []))
    placed = secret_launch_args(launch_secrets)   # metal-16: and the placeholders
    values.update((placed[i], marks[i]) for i in secret_arg_order(launch_secrets))
    return {i: values[a] for i, a in enumerate(argv) if a in values}


CHILD_SECRET_ARGS = '/frames/.fl-child-args'   # metal-16: launcher.c reads it for the app child, then removes it


def secret_arg_order(launch_secrets):
    """the argument positions of the --secret-arg values, in order (value n of the channel is position order[n])"""
    args = launch_secrets.get('args') or []
    return sorted(i for i in (launch_secrets.get('secret_args') or {}) if i < len(args))


def secret_launch_args(launch_secrets):
    """metal-16: the --app-arg/--secret-arg list as every Linux command line of the launch carries it: each secret value is
    @fl-secret:<nonce>:<n> (MEASURED lab 7: any account read the values in `ps` and /proc/<pid>/cmdline of three of the app's
    processes). The app's mldr points the guest argv at the values (Darling D320), so the app still sees them in order."""
    nonce, args = launch_secrets.get('nonce'), list(launch_secrets.get('args') or [])
    for n, i in enumerate(secret_arg_order(launch_secrets) if nonce else []):
        args[i] = '@fl-secret:%s:%d' % (nonce, n)
    return args


# metal-16 REV F3: the --secret-arg channel's limits, the one place run.py states them. launcher.c refuses a values file of
# SECRET_ARGS_FILE_MAX_BYTES or more, or more than SECRET_ARGS_MAX_VALUES values (runtime/arm-display/secret_args_file.h;
# mldr's D320 secret_argv.h has the same count), and the app then never starts. The file is the nonce line (17 bytes) and
# one line of 2 hex digits per value byte; __mldr_secret_argv, one environment string, is 18 bytes longer, well under Linux's
# MAX_ARG_STRLEN (128 KiB) for any file under the bound. So: under 96 KiB of file, about 48 KiB of values in all.
SECRET_ARGS_FILE_MAX_BYTES = 96 * 1024
SECRET_ARGS_MAX_VALUES = 4096


def check_secret_env_names(launch_secrets):
    """SEC-2490 INFO-3: refuse (RuntimeError) a --secret-env name the loader reserves (__mldr_*, case-sensitive like mldr's
    strncmp); the CLI refuses it first, this covers a payload it did not write. The message names the variable, never a value"""
    for name in sorted(launch_secrets.get('env') or {}):
        if name.startswith('__mldr_'):
            raise RuntimeError('--secret-env %s is reserved: the runner sets __mldr_* for the device' % name)


def check_secret_args_size(launch_secrets):
    """refuse (RuntimeError) --secret-arg values that launcher.c would refuse, before anything is built or run; the message
    names the limit, never a value"""
    if not launch_secrets.get('args'):
        return
    values = [launch_secrets['args'][i] for i in secret_arg_order(launch_secrets)]
    if len(values) > SECRET_ARGS_MAX_VALUES:
        raise RuntimeError('%d --secret-arg values; at most %d reach the app (launcher.c secret_args_file.h)'
                           % (len(values), SECRET_ARGS_MAX_VALUES))
    size = 17 + sum(2 * len(v.encode()) + 1 for v in values)
    if size >= SECRET_ARGS_FILE_MAX_BYTES:
        raise RuntimeError('the --secret-arg values take %d bytes as hex; the limit is under %d (96 KiB, launcher.c '
                           'secret_args_file.h), about 48 KiB of values in all' % (size, SECRET_ARGS_FILE_MAX_BYTES))


def _secret_arg_hex(launch_secrets):
    values = [launch_secrets['args'][i] for i in secret_arg_order(launch_secrets)]
    if any('\0' in v for v in values):
        raise RuntimeError('a --secret-arg value holds a NUL')
    return [v.encode().hex() for v in values]


def write_child_args(prefix, launch_secrets):
    """the values for launcher.c: a new 0600 file (never through a link a device process left there), the nonce, then one
    hex value per line. Written before every generation that uses them: launcher.c removes it once it has read it."""
    with guest_parent(guest_root(prefix), Path(prefix) / CHILD_SECRET_ARGS.lstrip('/')) as (d, name):   # SEC-H2: frames may be swapped
        with contextlib.suppress(FileNotFoundError):
            os.unlink(name, dir_fd=d)
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=d)
    with os.fdopen(fd, 'w') as f:
        f.write(''.join(x + '\n' for x in [launch_secrets['nonce'], *_secret_arg_hex(launch_secrets)]))
    return CHILD_SECRET_ARGS


CHILD_SECRET_ENV = '/frames/.fl-child-env'   # canon4.26: launcher.c reads it for the app child, then removes it


def write_child_env(prefix, launch_secrets):
    """the --secret-env values for launcher.c: NAME<TAB>value lines in a new 0600 file, never through a link. Written for each
    DisplayHost generation (metal-16: each one starts a new frames/, launcher.c removed the last copy, and the frames seed
    never holds one)."""
    if any('\n' in v or '\t' in v or '\0' in v for v in launch_secrets['env'].values()):
        raise RuntimeError('a --secret-env value holds a newline, tab or NUL')
    with guest_parent(guest_root(prefix), Path(prefix) / CHILD_SECRET_ENV.lstrip('/')) as (d, name):   # SEC-H2: frames may be swapped
        with contextlib.suppress(FileNotFoundError):
            os.unlink(name, dir_fd=d)
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=d)
    with os.fdopen(fd, 'w') as f:
        f.write(''.join('%s\t%s\n' % kv for kv in sorted(launch_secrets['env'].items())))
    return CHILD_SECRET_ENV


def remove_child_secret_files(prefix):
    """metal-16 REV F1: the launch secrets files go before frames/ is archived and when the runner ends (launcher.c
    removes each once read; this covers a generation that never read it)."""
    for rel in (CHILD_SECRET_ARGS, CHILD_SECRET_ENV):
        try:
            guest_unlink(guest_root(prefix), Path(prefix) / rel.lstrip('/'))
        except OSError:
            pass


NET_FAKES, NET_HITS = 'frostline-net.json', 'frostline-net.hits'   # net_calls.m: the fakes of `frostline net fake`, and how often each was met
NET_FAKES_MAX = 24 << 20


def net_carry(groot, old, new):
    """`net fake` and `net calls` hold over a relaunch: the next generation reads the fakes before its first call, and counts on"""
    for name in (NET_FAKES, NET_HITS):
        with contextlib.suppress(OSError):   # nobody asked: neither file is there, and the app keeps no record of its calls
            guest_write(groot, new / name, guest_read(groot, old / name, NET_FAKES_MAX))


def net_waiting(prefix, launch_secrets):
    """`net fake` before the start: the fakes came with the launch's private payload. After seed_frames, so that a relaunch takes
    what is in force then (net_carry), not these again."""
    if (launch_secrets or {}).get('net_fakes'):
        guest_write(guest_root(prefix), Path(prefix) / 'frames' / NET_FAKES, launch_secrets['net_fakes'].encode())


def seed_frames(frames):
    """the runner's own frames/ inputs, restored into every generation's new frames/: never a launch secrets file
    (metal-16 REV F1; the generation loop writes those itself, for DisplayHost only)."""
    return {p.name: p.read_bytes() for p in frames.iterdir() if p.is_file() and not p.name.startswith('.fl-child-')}


def place_secret_args(launch_secrets, prefix, env, channel=True):
    """the arguments to append to the app's arguments. With --secret-arg: a new nonce for this launch and (channel: a launch
    through DisplayHost) the values file, its path in env. Without: the list unchanged, env untouched."""
    if launch_secrets.get('args') and secret_arg_order(launch_secrets):
        launch_secrets['nonce'] = secrets.token_hex(8)
        _secret_arg_hex(launch_secrets)   # refuse a NUL before anything is written
        if channel:
            env['FROSTLINE_SECRET_ARGS_FILE'] = write_child_args(prefix, launch_secrets)
    return secret_launch_args(launch_secrets)


def secret_exec_env(env, launch_secrets):
    """a launch without DisplayHost: the app's mldr is this exec, so its own environment (owner-only /proc environ; mldr
    removes the variable before the guest runs) carries the values. Never env itself: that is recorded."""
    if not (launch_secrets or {}).get('nonce'):
        return env
    return dict(env, __mldr_secret_argv='%s:%s' % (launch_secrets['nonce'], ','.join(_secret_arg_hex(launch_secrets))))


def recorded_env(env):
    """metal-16: an environment as a record keeps it: a child variable's value (TestingEnvironmentVariables, a caller's child env)
    by its length only, as the jobs' spawn-env dumps keep it (arm-display/spawn_env_dump.h)"""
    return {k: '<%d bytes>' % len(v.encode()) if k.startswith('FROSTLINE_CHILD_ENV_') else v for k, v in env.items()}


def masked_launch(launch, launch_secrets):
    """record['launch'] as result.json keeps it: secret arguments as <secret:NAME> whatever their length, the environment as
    recorded_env has it. The real ones stay in memory for the relaunch and control/launch.json (host-owned, 0600)."""
    if not isinstance(launch, dict):
        return launch
    out, mask = dict(launch), launch_secrets.get('argv_mask') or {}
    if mask and isinstance(launch.get('argv'), list):
        out['argv'] = ['<secret:%s>' % mask[i] if i in mask else a for i, a in enumerate(launch['argv'])]
    if isinstance(launch.get('env'), dict):
        out['env'] = recorded_env(launch['env'])
    return out


def recorded_launch_args(launch_secrets):
    """the launch's --app-arg/--secret-arg list as result.json keeps it: each secret argument as <secret:NAME>"""
    marks = launch_secrets.get('secret_args') or {}
    return ['<secret:%s>' % marks[i] if i in marks else value for i, value in enumerate(launch_secrets['args'] or [])]


def record_writer(record, args, run, launch_secrets, prefix_fn):
    """go-device-worker r2: the record writer (main()'s closures before r2), shared by main() and a resumed runner.
    prefix_fn() is the launch prefix; it raises NameError while main() has not made it yet."""
    def compact(value):
        # lab 4 L4-0129: the resource view and runtime additions records carry per-entry lists (MEASURED lab 4: 26,679 base layer
        # links, 1,179 symlinks, 821 addition copies, 979 executable links = 16.9 of a 17.2 MB result.json). save() runs at
        # steps and stages, so a warm launch rewrote them 4 times (69 MB of writes; every replaced copy is freed, i.e. discards).
        # result.json keeps every scalar and short list; a list over 64 entries becomes {elided, count}. The in-memory record
        # (the after() checks, relaunch generations) is unchanged; a reused view's full record stays in its generation store.
        if isinstance(value, dict):
            return {k: compact(v) for k, v in value.items()}
        if isinstance(value, SpilledList):
            return {'elided': 'list', 'count': value.count}
        if isinstance(value, list) and len(value) > 64:
            return {'elided': 'list', 'count': len(value)}
        return value

    def write(filename, full):
        # lab 4 L4-0047: atomic replace; a teardown kill during an in-place rewrite left an empty 0-byte record (MEASURED)
        out = record if full else {k: compact(v) if k in ('resource_view', 'runtime_additions') else v
                                   for k, v in record.items()}
        if 'launch' in out:
            out = dict(out, launch=masked_launch(out['launch'], launch_secrets))
        text = json.dumps(out, separators=(',', ':'), default=view_json_default)
        for name, value in launch_secrets['redact']:   # canon4.26 goal 2: a secret value never reaches the record
            text = text.replace(json.dumps(value)[1:-1], '<secret:%s>' % name)
        guest_write(run, run / filename, text + '\n')   # SEC-H2: never through a link the guest put at the temp's name

    _shader_sig = [None]
    _err = {'pos': 0}   # shader_counts' place in stderr.log (guest_lines) and the counts read so far

    def shader_inputs_changed():
        """Cheap stat-only check for the idle wait loop: True only when stderr.log or gl-shaders-*.json changed since last save,
        or the last save's read of stderr.log stopped at its budget (the next save reads on, as the resident worker's behind)."""
        try:
            frames_dir = Path(prefix_fn()) / 'frames'
        except NameError:
            return False
        es = guest_lstat(run, run / 'stderr.log')   # SEC-H2: lstat'd by the folder fd, no link followed
        err_sig = es and (es.st_ino, es.st_size, es.st_mtime_ns)
        groot = guest_root(frames_dir.parent)
        sig = (err_sig, tuple((n, s.st_size, s.st_mtime_ns) for n in gl_shader_names(groot, frames_dir) for s in [guest_lstat(groot, frames_dir / n)] if s))
        if sig == _shader_sig[0] and not _err.get('behind'):
            return False
        _shader_sig[0] = sig
        return True

    def shader_counts():
        try:
            Path(prefix_fn())
        except NameError:
            return
        # L3-0357: count only observed compiler failures. None means the CVMS hook did not activate.
        gl_total, gl_active = 0, False
        cvms_stages = dict.fromkeys(('gl_shader_build_count', 'gl_shader_content_count', 'gl_shader_content_failed',
                                     'gl_shader_function_count', 'gl_shader_function_failed'), 0)
        groot, frames = guest_root(prefix_fn()), Path(prefix_fn()) / 'frames'
        for name in gl_shader_names(groot, frames):
            try:
                data = json.loads(guest_read(groot, frames / name, 4096))
                if isinstance(data, dict) and data.get('gl_shader_counter_active') is True and type(data.get('gl_shader_build_failed')) is int and data['gl_shader_build_failed'] >= 0:
                    gl_active = True
                    gl_total += data['gl_shader_build_failed']
                    for stage in cvms_stages:
                        value = data.get(stage, 0)
                        if type(value) is int and value >= 0:
                            cvms_stages[stage] += value
            except (OSError, ValueError):
                pass
        record['gl_shader_build_failed'] = gl_total if gl_active else None
        record['gl_shader_counter_active'] = gl_active
        record.update({k: v if gl_active else None for k, v in cvms_stages.items()})

        def take(c, line):
            failed_shaders, dh_retries = c['failed'], c['dh_retries']   # REVIEW-1675 #1: launcher.c dropped DisplayHost's cache at run time and restarted it uncached
            if line.startswith('frostline-dhcache uncached retry') and len(dh_retries) < 16:
                dh_retries.append(line.strip()[len('frostline-dhcache uncached retry '):][:200])
            if line.startswith('frostline-dhcache refused '):   # launcher.c, a cache that DisplayHost may not run without: it ended there
                c['dh_refused'] = line.strip()[len('frostline-dhcache refused '):][:200]
            c['metal'] += line.strip() == 'frostline-metal-pipeline-failed' or ('Indium: compute pipeline ' in line and 'was not created (VkResult ' in line)
            c['metal_shader'] += line.startswith('FLIndiumMetal: newLibraryWithSource:') and ' failed after ' in line
            failed = re.search(r'frostline-gl-shader-build-failed pid=\d+ failure=\d+ shader_sha256=([0-9a-f]{64}|unavailable) flags=(0x[0-9a-f]+) rc=(\d+)', line)
            if failed:
                c['logged'] += 1
                identity = failed.groups()
                if identity in failed_shaders or len(failed_shaders) < 4096:
                    failed_shaders[identity] = failed_shaders.get(identity, 0) + 1
                else:
                    c['truncated'] = True

        try:   # stderr.log read on from the last save, a bounded amount each time (guest_lines, a chunk at a time); its counts kept in _err
            for fresh, lines in guest_lines(run, run / 'stderr.log', _err):
                if fresh or 'c' not in _err:
                    _err['c'] = {'metal': 0, 'metal_shader': 0, 'failed': {}, 'logged': 0, 'truncated': False, 'dh_retries': []}
                for line in lines:
                    take(_err['c'], line)
        except OSError:
            pass
        c = _err.get('c') or {'metal': 0, 'metal_shader': 0, 'failed': {}, 'logged': 0, 'truncated': False, 'dh_retries': []}
        if _err.get('carry'):   # the unfinished last line is counted now and committed once it ends (shader.go: as a full re-read counts it)
            c = dict(c, failed=dict(c['failed']), dh_retries=list(c['dh_retries']))
            take(c, _err['carry'].decode('utf-8', 'replace'))
        failed_shaders, dh_retries = c['failed'], c['dh_retries']
        metal_failed, metal_shader_failed, logged_build_failures, shader_ids_truncated = c['metal'], c['metal_shader'], c['logged'], c['truncated']
        record['gl_shader_build_failed'] = max(gl_total, logged_build_failures) if gl_active or logged_build_failures else None
        record['gl_shader_counter_active'] = gl_active or bool(logged_build_failures)
        record['metal_pipeline_failed'] = metal_failed
        record['metal_shader_build_failed'] = metal_shader_failed
        record['gl_shader_failures'] = [dict(shader_sha256=key[0], flags=key[1], return_code=int(key[2]), count=count)
                                        for key, count in sorted(failed_shaders.items())]
        record['gl_shader_ids_truncated'] = shader_ids_truncated
        dh = record.get('displayhost_cache')
        if dh_retries and isinstance(dh, dict) and dh.get('state') in ('mapped', 'uncached-retry'):
            # the stderr line can come from any process in the run: it only ever downgrades this run's own claim
            record['displayhost_cache'] = dict(dh, state='uncached-retry', retried=dh_retries)
        if c.get('dh_refused') and isinstance(dh, dict) and dh.get('state') in ('mapped', 'refused'):   # the same: a downgrade only
            record['displayhost_cache'] = dict(dh, ok=False, state='refused', reason=c['dh_refused'])
        try:
            counters = {k: record.get(k) for k in ('gl_shader_build_failed', 'gl_shader_counter_active', 'gl_interpreter_forced', 'metal_pipeline_failed', 'metal_shader_build_failed', *cvms_stages)}
            guest_write(guest_root(prefix_fn()), Path(prefix_fn()) / 'frames/shader-counters.json', json.dumps(counters))
        except OSError:
            pass

    def save():
        shader_counts()
        if args.full_record:   # `down` reads at most 4 MiB; a full record was 19.5 MB (MEASURED lab 2): the compact form too
            write('result.compact.json', False)
        write('result.json', args.full_record)

    return compact, shader_inputs_changed, shader_counts, save


# ---------------------------------------------------------------------------------------------------------------------------
# go-device-worker r2 (inbox DESIGN-go-device-worker.md section 9.1): an idle installed device's runner execs the kit's Go
# worker in place (same PID, children, channel and locks) and is execed back into this file for every event that needs it.

_PARK_S_KEYS = ('INFRA', 'SRC', 'LIMITS', 'additions', 'app', 'app_copy', 'args', 'argv', 'base_layer', 'base_layer_cache',
                'base_layer_module', 'bootstrap', 'build', 'cache_view', 'control', 'dns_process', 'dyld_cache',
                'dyld_cache_pending', 'dyld_cache_leases', 'runner_lock', 'park_fds', 'env', 'geo_dir', 'guest_policy', 'guest_roots', 'h', 'integrity',
                'nonce', 'plistlib', 'prefix', 'receipt', 'record', 'resource_view', 'run', 'seeded', 'users',
                'users_seed', 'verdict_module', 'view_binding', 'workspace', 'xct', 'launch_secrets',
                'prefix_id')   # SEC-2525 L2: a resumed runner refuses a swapped prefix too
_PARK_L_KEYS = ('generation', 'start', 'snapshots', 'servers', 'prev_request', 'gen_start', 'policy_offset', 'policy_checked',
                'killed_app', 'gen_hang', 'gen_apps', 'dev_app', 'dev_exe', 'dev_registered', 'live_receipts', 'gen_reg_key',
                'dyld_cache_pending', 'server_dir', 'device_generation_offset', 'asked_at', 'relaunched')
_PARK_ALLOWED = {('builtins', n) for n in ('set', 'frozenset', 'bytearray', 'complex', 'slice', 'range')} | {
    ('pathlib', 'PosixPath'), ('pathlib', 'PurePosixPath'), ('pathlib._local', 'PosixPath'), ('argparse', 'Namespace'),
    ('collections', 'OrderedDict'), ('collections', 'defaultdict'), ('_codecs', 'encode'), ('copyreg', '_reconstructor'),
    ('builtins', 'object')}
RUNNER_PARK = {'tried': None, 'why': None, 'latched': None}
# A runner parks once nobody has relaunched or frozen its app for this long. Coming back takes it 0.3 s (MEASURED lab, 12-23, Python and
# its code), which somebody who works on the app would pay at every relaunch. An app that was only started, by itself or by taking a
# warm phone, has shown no such somebody: its runner waits for the last look at the start (20 s) and little more, and the first relaunch
# pays the way back once.
PARK_QUIET_S = 300.0
PARK_FIRST_S = 30.0
PAUSED_S = 15.0   # the runner's loop passes at least every 5 s; a longer gap is a pause of the whole device


SLEEPS = 'sleeps-between-calls'   # in the control folder: the core lets this device sleep while nobody calls it (up --sleep-idle)


def asked_since_pause(asked_at, last_pass, now, control=None):
    """when somebody last asked for this app: a device that was paused and runs again has just been taken up by somebody (a prepared
    fork that is handed out rested for longer than PARK_QUIET_S), so its runner does not park at that moment. A device that sleeps
    between calls stands still before nearly every call: there a gap says nothing of a person"""
    paused = now - last_pass > PAUSED_S and not (control is not None and (Path(control) / SLEEPS).exists())
    return now if paused else asked_at
_RESUME_SEEN = {}   # #1212 review 2: the resume record as far as it was read, for the failure path


def own_cache_row(args, SRC):
    """The descriptor's row of the library cache that this launch's runtime brings itself, by the build its sealed layer names; None
    for a runtime whose libraries are files. Asked only when no composed runtime was given."""
    if args.runtime_base_layer is None:
        return None
    receipt = args.runtime_base_layer / 'receipt.json'
    assert sha(receipt) == args.runtime_base_layer_receipt, 'base layer receipt differs from its launch pin'
    pins = load('runtime_pins', SRC / 'ui-runtime-inputs/runtime_pins.py')
    return pins.OWN_CACHES.get(json.loads(receipt.read_text())['runtime_build'])


def sealed_runtime(args):
    """The runtime of a launch whose libraries exist only in the runtime's own cache: nothing is composed, the sealed layer is the whole
    runtime and its inventory names every file of it. The layer itself is verified where every launch verifies it (base_layer.py)."""
    layer = args.runtime_base_layer.resolve(strict=True)
    inventory = json.loads((layer / 'receipt.json').read_text())['inventory_sha256']
    return {'receipt_sha256': args.runtime_base_layer_receipt, 'manifest_sha256': inventory, 'tree': str(layer),
            'runtime_root': str(layer / 'RuntimeRoot'), 'manifest': {}, 'composition_directory': None}


def cached_frameworks(own_cache, cache, row, names):
    """{name: input} of the frameworks DisplayHost opens, for a runtime that has them in its own cache only: the path is the install
    name, which dyld answers from the cache, and the identity is the image's UUID, which the build's row must name."""
    inputs = {}
    for name in names:
        install = '/System/Library/%s/%s.framework/%s' % ('Frameworks' if name == 'QuartzCore' else 'PrivateFrameworks', name, name)
        uuid = row['images'].get(install)
        inputs[name] = {'path': own_cache.image(cache, install, uuid), 'uuid': uuid, 'cache': cache['uuid']}
    return inputs


class IntegrityRevoke:
    """lab 4 L4-0048: a stopped integrity check stops the app (and lab 2 C55 the device host). A class rather than a closure
    so the base-layer check a parked runner hands over (go-device-worker r3) still reaches this run's record and sessions."""
    def __init__(self, integrity, record):
        self.integrity, self.record = integrity, record

    def __call__(self, reason):
        integrity = self.integrity
        integrity['revoked'] = reason
        self.record['integrity_revoked'] = {'reason': reason, 'wall': time.time()}
        print('frostline-integrity revoked ' + json.dumps({'reason': reason}), file=sys.stderr, flush=True)
        for key in ('app_session', 'device_session'):   # lab 2 C55: the device host too
            if integrity.get(key) is not None:
                try:
                    os.killpg(integrity[key], signal.SIGTERM)
                except OSError:
                    pass


CUSTODY_CHECK_THREAD = 'base-layer-custody-check'


def _sleeping_checks(S):
    """thread idents of base-layer checks that only sleep (go-device-worker r3), from the run's base_layer_cache module"""
    blc = S.get('base_layer_cache')
    return blc.sleeping_idents() if hasattr(blc, 'sleeping_idents') else set()


def runtime_walk_start(args, store, verdicts):
    """the walk over the composed runtime (every file's identity: 180 ms of a start, MEASURED), begun in the kit's helper while the runner
    prepares what does not depend on it; runtime_settle takes its answer. None: the runner walks where it asks, as without the helper"""
    home = os.environ.get('FROSTLINE_HOME')
    if store is None or not store.enabled or args.runtime_composition is None or not home or os.environ.get('FROSTLINE_DEV_OVERLAY_EXPECTED'):
        return None
    helper = os.path.join(home, 'stack/tools/frostline-resident')
    if not os.access(helper, os.X_OK):
        return None
    with contextlib.suppress(OSError):   # no such tree: the check that follows says so
        return verdicts.Walk(store, args.runtime_composition, helper)


def runtime_settle(owed, walk, runtime, integrity):
    """OWED: what the runner took from the last full check of the runtime, before it knew that the tree is still the one that was checked.
    It is known here, before a view of that runtime is chosen or a program of it starts. Another identity: the full check, now."""
    if not owed:
        return
    identity, entries = walk.result()
    owed['step'].update(tree_entries=entries, tree_identity=identity)
    integrity['runtime_tree'] = identity
    if identity == owed['identity']:
        owed['step']['verdict'] = 'hit'
        return
    owed['step']['verdict'] = 'changed since'
    verified = owed['verify']()
    if (verified.get('pass') is not True or verified.get('receipt_sha256') != runtime['receipt_sha256']
            or verified.get('manifest_sha256') != runtime['manifest_sha256']):
        raise RuntimeError('the iOS runtime is not the one that was installed')


def _resident_module():
    """the kit's park helper (stack/tools/frostline_resident.py), or None"""
    home = os.environ.get('FROSTLINE_HOME')
    if not home or os.environ.get('FROSTLINE_DEV_OVERLAY_EXPECTED'):
        return None
    spec = importlib.util.spec_from_file_location('frostline_resident_runner', os.path.join(home, 'stack/tools/frostline_resident.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _ParkPickler:
    """pickles the runner's state; modules, this file's objects and loaded modules' objects go by reference"""
    def __init__(self, f):
        import pickle
        import types
        outer = self
        self.mods = {id(m): n for n, (_, _, m) in _LOADED.items()}

        class P(pickle.Pickler):
            def persistent_id(self, obj):
                return outer.pid(obj, types)
        self.p = P(f, protocol=4)

    def pid(self, obj, types):
        if isinstance(obj, types.ModuleType):
            n = self.mods.get(id(obj))
            if n:
                return ('module', n)
            if sys.modules.get(obj.__name__) is obj:
                return ('stdmod', obj.__name__)
            raise ValueError('module %s cannot be handed over' % obj.__name__)
        if isinstance(obj, type) or isinstance(obj, (types.FunctionType, types.MethodType)):
            if getattr(obj, '__module__', None) == __name__ and '<locals>' not in obj.__qualname__:
                return ('own', obj.__qualname__, None)
            return None if not isinstance(obj, (types.FunctionType, types.MethodType)) else ('drop', getattr(obj, '__qualname__', '?'))
        cls = type(obj)
        if isinstance(obj, subprocess.Popen) or (cls.__name__ == 'AdoptedChild' and cls.__module__.startswith('frostline_resident')):
            return ('child', obj.pid, obj.returncode, park_pidfd(obj))   # r3: a child adopted on an earlier resume goes the same way
        if cls.__module__ == __name__ or cls.__module__ in _LOADED:
            if getattr(cls, '__getstate__', object.__getstate__) is not object.__getstate__:   # PARK-PICKLE: its own data-only form
                state = obj.__getstate__()
            elif hasattr(obj, '__dict__'):
                state = dict(vars(obj))
            else:
                state = {k: getattr(obj, k) for k in getattr(cls, '__slots__', ()) if hasattr(obj, k)}
            if isinstance(obj, dict):   # #1212 review 1: a dict subclass (base_layer_cache._LazyEntries) keeps its mapping too
                return ('obj', cls.__module__, cls.__qualname__, state, dict.copy(obj))
            return ('obj', cls.__module__, cls.__qualname__, state)
        return None

    def dump(self, obj):
        self.p.dump(obj)


def _park_unpickle(data):
    import io
    import pickle
    f = io.BytesIO(data)

    class Plain(pickle.Unpickler):   # review 1212 (integrity): the manifest is data only, no class at all
        def find_class(self, mod, name):
            raise pickle.UnpicklingError('%s.%s in the runner state manifest' % (mod, name))
    loaded = Plain(f).load()   # plain {name: (path, sha256)}
    if not isinstance(loaded, dict) or not all(isinstance(k, str) and isinstance(v, tuple) and len(v) == 2
                                               and all(isinstance(x, str) for x in v) for k, v in loaded.items()):
        raise RuntimeError('go-device-worker: malformed runner state')
    mods = {}

    def module(name):
        if name not in mods:
            path, digest = loaded[name]
            if sha(path) != digest:
                raise RuntimeError('go-device-worker: %s changed while the runner was parked' % path)
            mods[name] = load(name, path)
        return mods[name]

    class U(pickle.Unpickler):
        def find_class(self, mod, name):
            if (mod, name) not in _PARK_ALLOWED and not (mod == 'builtins' and name in ('str', 'int', 'float', 'bool', 'tuple', 'list', 'dict', 'bytes')):
                raise pickle.UnpicklingError('%s.%s is not allowed in a runner handoff' % (mod, name))
            return super().find_class(mod, name)

        def persistent_load(self, pid):
            kind = pid[0]
            if kind == 'module':
                return module(pid[1])
            if kind == 'stdmod':   # only a module this runner has already imported (no import from the state)
                if pid[1] not in sys.modules:
                    raise pickle.UnpicklingError('module %s is not loaded' % (pid[1],))
                return sys.modules[pid[1]]
            if kind == 'drop':
                return None
            if kind == 'child':
                return _resident_module_any().AdoptedChild(int(pid[1]), pidfd=pid[3], returncode=pid[2])   # reaped: never waited for
            if kind == 'own':
                target = globals()
                for part in pid[1].split('.'):
                    target = target[part] if isinstance(target, dict) else getattr(target, part)
                return target
            if kind == 'obj':
                modname, qual, state = pid[1:4]
                target = module(modname) if modname != __name__ else None
                cls = None
                for part in qual.split('.'):
                    cls = (globals()[part] if target is None else getattr(target, part)) if cls is None else getattr(cls, part)
                o = cls.__new__(cls)
                for k, v in state.items() if not hasattr(cls, '__setstate__') else o.__setstate__(state) or ():
                    object.__setattr__(o, k, v)
                if len(pid) > 4:
                    if not isinstance(o, dict) or not isinstance(pid[4], dict):
                        raise pickle.UnpicklingError('%s.%s carries a mapping but is not a dict' % (modname, qual))
                    dict.update(o, pid[4])   # no __missing__: a lazy 'entries' left unloaded stays lazy
                return o
            raise pickle.UnpicklingError('unknown persistent id %r' % (kind,))
    return U(f).load()


class _GraceResume(Exception):
    """go-device-worker r4: a runner resumed in the unrequested-exit grace wait skips the generation it already ended"""


def _park_wait(what):
    """a reason that goes away by itself: `frostline status` shows it, the log does not"""
    return 'busy: ' + what


def runner_park_ready(S, L, grace=False):
    """None when this idle generation (GRACE: this ended generation's unrequested-exit wait) can park, else why not
    (noted once per reason, runner_park_stays)"""
    args, ls = S.get('args'), S.get('launch_secrets') or {}
    if not os.environ.get('FROSTLINE_HOME') or os.environ.get('FROSTLINE_DEV_OVERLAY_EXPECTED'):
        return 'off'
    if RUNNER_PARK['latched']:   # #1212 review 2: the worker failed once in this run (a 'stay'): never park again
        return 'go worker failed: %s' % RUNNER_PARK['latched']
    if args.no_park:
        return 'parking off (variant nopark)'
    if (box := getattr(_resident_module(), 'park_box_off', lambda: 'parking off (admin: no park helper)')()) is not None:
        return box   # the box admin's /etc/frostline/park, as nsd copied it into this namespace at the core's start
    stays = [why for why, holds in (   # every one that holds: with only the first named, taking it away showed the next (12-23)
        ('XCTest sessions keep the Python runner', S.get('xct')),
        ('idle parking requires relaunch requests (omit norelaunch from --variant)', not args.relaunch_requests),
        ('launch secrets', ls.get('env') or ls.get('args') or ls.get('redact'))) if holds]
    if stays:
        return '; '.join(stays)
    page = TIME_PAGE.get('page')   # its only writer and its switch and take service live in this process
    if grace and (page is not None or L.get('device') is None):   # a minute at most, and often a relaunch in it; without a device
        return _park_wait('the app has just ended')                # host nothing of the ended generation is left to hand over
    if grace:
        return _park_threads_idle(S)
    if L.get('relaunch') is not None or not L.get('policy_checked') or len(L.get('snapshots') or ()) < 4:
        return _park_wait('the app is starting')
    if L['generation'] > 1 and not L.get('gen_hang') and not (Path(S['prefix']) / 'frames/client-pid.txt').exists():
        return _park_wait('the app is starting')
    asked = time.monotonic() - L.get('asked_at', float('-inf'))
    if not L.get('relaunched') and asked < PARK_FIRST_S:
        return _park_wait('the app was started less than %d s ago' % PARK_FIRST_S)
    if L.get('relaunched') and asked < PARK_QUIET_S or page is not None and page.park_busy():
        return _park_wait('the app was relaunched or frozen less than %d minutes ago, or is frozen' % (PARK_QUIET_S / 60))
    if icons_due(L.get('record') or {}, L['generation']) or questions_due(args, L.get('record') or {}, L['generation']):
        return _park_wait('its drawn icons are being kept')
    proc, dead = L.get('proc'), L.get('server_dead')   # a server that died takes its app along
    if proc is None or proc.returncode is not None or L.get('device') is not None and getattr(proc, 'pidfd', None) is None or dead and dead.is_set():
        return _park_wait('the app is ending')
    return _park_threads_idle(S)


def _park_threads_idle(S):
    pending = S.get('pending') or []
    sleeping = _sleeping_checks(S)
    others = [t.name for t in threading.enumerate() if t is not threading.main_thread() and t.name != 'server-watch'
              and not (t.name.startswith('ThreadPoolExecutor-') and not pending)
              and not (t.name == CUSTODY_CHECK_THREAD and t.ident in sleeping)]
    if others:   # transient (a walking custody check, the view check, store keepers)
        return _park_wait('a check of the runtime is running')
    return None


def runner_park(S, L, grace=None):
    """Exec the Go runner worker in place. Returns only when parking was not possible (why); the loop goes on in Python.
    GRACE (r4): the monotonic end of the unrequested-exit wait this park is for."""
    fr = _resident_module()
    if fr is None:
        return 'off'
    blc = S.get('base_layer_cache')
    sleepers = []
    if hasattr(blc, 'park_sleepers'):   # go-device-worker r3: sleeping checks go along; none can start walking from here
        sleepers = blc.park_sleepers({CUSTODY_CHECK_THREAD})
        if sleepers is None:
            return _park_wait('a check of the runtime is running')
    try:
        return _runner_park(S, L, fr, sleepers, grace)
    finally:
        if hasattr(blc, 'park_sleepers'):
            blc.release_sleepers()   # still here: the checks sleep on (or wake) as before


def runner_park_note(S, **note):
    """PARK-PICKLE: the park's outcome in the record and in the host-owned control folder, where `frostline status` reads it"""
    rp = S['record']['runner_park'] = dict(S['record'].get('runner_park') or {'parks': 0}, **note, at_utc=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()))
    with contextlib.suppress(OSError, KeyError, TypeError):
        tmp = Path(S['control']) / '.runner-park.json.tmp'
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600), 'w') as f:
            json.dump(rp, f)
        os.rename(tmp, Path(S['control']) / 'runner-park.json')


def runner_park_stays(S, why):
    """the runner stays for WHY: noted when it is another reason than before, and said in the log unless it goes away by itself"""
    if why is None or why == RUNNER_PARK['why']:
        return
    RUNNER_PARK['why'] = why
    runner_park_note(S, parked=False, stays=why)
    if not why.startswith(_park_wait('')):
        sys.stderr.write('frostline-resident: runner stays in Python: %s\n' % why)
        sys.stderr.flush()


def held_lock_fds():
    """PARK-LOCKS: this runner's fds holding a flock or OFD lock (leases, runner.lock, the DisplayHost copy's), read from the
    kernel. Each is CLOEXEC: a park that dropped one let a sweep take what the parked run still used (12-13, its DisplayHost)"""
    def held(name):
        with contextlib.suppress(OSError), open('/proc/self/fdinfo/' + name) as f:
            return any(line.split()[2:3] in (['FLOCK'], ['OFDLCK']) for line in f if line.startswith('lock:'))
    return sorted(int(n) for n in os.listdir('/proc/self/fdinfo') if held(n))


_PARK_LOCKS = ('runner_lock', 'dyld_cache_leases', 'bootstrap_lock', 'park_fds')   # the locks a park carries (park_fds: an earlier park's)


_PARK_PIDFDS = []


def park_pidfd(child: object) -> int | None:
    """an inheritable pidfd for a live child the park carries, opened while it is unreaped (so the process, not a reused PID
    number); the resumed runner adopts it from this fd. None for one that has ended or, adopted without one, is unverified"""
    if child.returncode is not None or (not isinstance(child, subprocess.Popen) and child._pidfd is None):
        return None
    fd = os.dup(child._pidfd) if not isinstance(child, subprocess.Popen) else os.pidfd_open(child.pid)
    os.set_inheritable(fd, True)
    _PARK_PIDFDS.append(fd)
    return fd


def park_lock_fds(S):
    """(the locks this runner holds, a refusal naming any outside _PARK_LOCKS: one held by accident would stall others all park)"""
    named = {fd for k in _PARK_LOCKS for fd in (S.get(k) if isinstance(S.get(k), list) else [S.get(k)]) if fd is not None}
    named |= {f.fileno() for f in globals().get('_STABLE_LIVE_LOCKS', ())}   # .sr-live-<key>: release_stale_stable reads it free
    if (page := TIME_PAGE.get('page')) is not None:
        named.add(page.lock_fd)   # the page's owner lock: the warden takes the runner for dead without it
    held = held_lock_fds()
    other = [os.path.realpath('/proc/self/fd/%d' % fd) for fd in held if fd not in named]   # never raises
    return held, 'a lock outside the park set: %s' % ', '.join(other) if other else None


def _runner_park(S, L, fr, sleepers, grace=None):
    record, run, control, prefix, args = S['record'], S['run'], S['control'], S['prefix'], S['args']
    S['park_fds'], why = park_lock_fds(S)   # the worker, and the runner it execs back, hold them (resume makes them private again)
    if why:
        return why
    with contextlib.suppress(OSError):   # this process's verdicts are written; the store goes over as data, reopened on use
        _VERDICTS is not None and _VERDICTS.flush()
    # without a device host the app is this runner's own child, and its darlingserver this generation's (kept: none)
    device, kept, proc, page = L['device'], L['kept_server'], L['proc'], TIME_PAGE.get('page')
    left, saving = [], time.time()
    server = kept if kept is not None else L['server']
    gen_fd = device.channel.fileno() if device is not None else park_pidfd(proc)   # readable once the generation has ended
    if gen_fd is None:
        return _park_wait('the app is ending')   # the loop reads it
    reap_fd = getattr(proc, 'stage_reap_fd', None)   # the pipe of a directly started stage one, read at the generation's end
    if grace is None and S.get('geo_dir') is not None:   # as the loop does every 15 s; `down` ends a parked runner without a save
        record['geo_cache_end'] = geo_caches(S['users'], S['geo_dir'], seed=False, left=left,
                                             dropped=record.setdefault('held_caches_dropped', []))
    state = {'sleepers': sleepers, 'time_page': page, 'archive_ids': dict(_ARCHIVE_IDS), 'S': {k: S.get(k) for k in _PARK_S_KEYS}, 'L': {k: L.get(k) for k in _PARK_L_KEYS},
             'loaded': {n: (p, d) for n, (p, d, _) in _LOADED.items()}, 'verdicts': _VERDICTS,
             'gen': {'pid': proc.pid, 'pidfd': gen_fd, 'reap_fd': reap_fd} if device is None else
                    {'pid': proc.pid, 'ticks': proc.ticks, 'gen': proc.gen},
             'device': None if device is None else {'pid': device.pid, 'fd': device.channel.fileno(), 'pidfd': park_pidfd(device)},
             'server': {'pid': server.proc.pid, 'argv': server.argv, 'exec_dir': server.exec_dir, 'prefix': server.prefix,
                        'pidfd': park_pidfd(server.proc), 'kept': kept is not None},
             'self_sha256': sha(PROVIDER_ENTRYPOINT)}
    if grace is not None:
        state.update(at='grace', grace=grace)
    import io
    import pickle
    n = record['_park_n'] = int(record.get('_park_n', 0)) + 1   # before the pickle: the runner execed back counts on from it
    runner_park_note(S, parks=n, parked=True, stays=None)   # a refusal from here on is noted over it by the caller
    buf = io.BytesIO()
    try:
        pickle.dump({n: (p, d) for n, (p, d, _) in _LOADED.items()}, buf, protocol=4)   # read first, to resolve the rest
        _ParkPickler(buf).dump(state)
    except Exception as error:   # noqa: BLE001 - an object that cannot be handed over keeps the runner here
        return 'state: %r' % (error,)
    data = buf.getvalue()
    path = Path(control) / ('runner-park-%d.pickle' % n)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
    except OSError as error:
        return 'state file: %r' % (error,)
    S['save']()   # result.json is current when the worker takes over (it only refreshes the live shader counters)
    kept_fds = (S['park_fds'] + (page.park_fds() if page is not None else []) + ([reap_fd] if reap_fd is not None else [])
                + ([gen_fd] if device is not None else []))   # a pidfd of park_pidfd's is inheritable, and closed with the rest
    for fd in kept_fds:
        os.set_inheritable(fd, True)
    rec = {'state_file': str(path), 'state_sha256': hashlib.sha256(data).hexdigest(), 'state_bytes': len(data),
           'channel_fd': gen_fd if device is not None else None, 'generation_pidfd': gen_fd if device is None else None,
           'device_pid': device.pid if device is not None else None, 'kept_server_pid': server.proc.pid,
           'generation_pid': proc.pid, 'control': str(control), 'run_dir': str(run),
           'deadline_monotonic': L['start'] + args.seconds if grace is None else min(grace, L['start'] + args.seconds),
           'teardown_wakes': grace is not None,
           'time_page': page is not None,   # its requests wake the runner
           'caches': None if grace is not None or S.get('geo_dir') is None else {
               'home': str(S['users']), 'folders': [str(rel) for rel in DEVICE_CACHES.values()],
               # held on disk (hold_caches): nothing to copy, the worker only looks at their size
               'held': [str(Path(S['geo_dir']) / HELD_CACHES[key][0]) for key, how in (record.get('held_caches') or {}).items() if how == 'held'],
               'held_max': DEVICE_CACHE_QUOTA,
               'saved_unix': 0 if left else saving,   # what the folders got since then is not saved; 0: nor is all from before
               'look_s': PARKED_CACHE_LOOK_S[0], 'look_monotonic': time.monotonic() + min(
                   PARKED_CACHE_LOOK_S[0] * 2 ** int((record.get('runner_park') or {}).get('cache_saves', 0)), PARKED_CACHE_LOOK_S[1])},
           'wake_monotonic': min((e['wake_monotonic'] for e in sleepers), default=0),
           'keep_fds': fr.inherited_fds(),
           'shader': {'frames': str(Path(prefix) / 'frames'), 'stderr': str(Path(run) / 'stderr.log'),
                      'interpreter_forced': record.get('gl_interpreter_forced')}}
    resume = [sys.executable, *_without_resume_args(sys.orig_argv[1:])]   # the same command line: killrun and ps see the same runner
    try:
        why = fr.park('runner', rec, resume, tools_dir=os.path.join(os.environ['FROSTLINE_HOME'], 'stack/tools'),
                      hold=(signal.SIGINT,))   # best-effort across exec switches; `down` is the guaranteed cleanup path
    finally:   # still here
        while _PARK_PIDFDS:
            os.close(_PARK_PIDFDS.pop())
        for fd in kept_fds:
            os.set_inheritable(fd, False)
    try:
        path.unlink()
    except OSError:
        pass
    return why


def _without_resume_args(argv):
    """argv without the --resume-fd N --resume-sha256 H a previous resume added (r3 live: the second park handed the stale
    pair back first, and the next resume read the old fd)"""
    out, i = [], 0
    while i < len(argv):
        if argv[i] in ('--resume-fd', '--resume-sha256') and i + 1 < len(argv):
            i += 2
            continue
        out.append(argv[i])
        i += 1
    return out


def runner_resume_state():
    """(state, resume record) for a runner execed back by the Go worker (--resume-fd in argv), or (None, None) for a normal
    start. A 'stay' (the worker refused its record or failed) brings this runner's own sealed record back; its state file
    is read the same way, so the runner goes on in Python."""
    argv = sys.argv
    if '--resume-fd' not in argv:
        return None, None
    fr = _resident_module_any()
    i = argv.index('--resume-fd')
    fd, digest = int(argv[i + 1]), argv[argv.index('--resume-sha256') + 1]
    del sys.argv[i:i + 4]
    rec = fr.read_sealed(fd, digest, 'runner-resume')
    _RESUME_SEEN['rec'] = rec
    if 'state_file' not in rec:   # 'stay' from a refusal: the original record (still sealed, ours)
        rec = dict(fr.read_sealed(int(rec['handoff_fd']), str(rec['handoff_sha256']), 'runner'), event='stay', why=rec.get('why'))
        _RESUME_SEEN['rec'] = rec
    sfd = os.open(rec['state_file'], os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)   # one fd: identity, type, size, bytes
    try:
        st = os.fstat(sfd)
        want = rec.get('state_bytes')
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) & 0o077 \
                or (want is not None and st.st_size != want) or st.st_size > 512 * 1024 * 1024:
            raise RuntimeError('go-device-worker: the runner state file is not the one written')
        with os.fdopen(os.dup(sfd), 'rb') as f:
            data = f.read()
    finally:
        os.close(sfd)
    if hashlib.sha256(data).hexdigest() != rec['state_sha256']:
        raise RuntimeError('go-device-worker: the runner state file does not match its digest')
    try:
        os.unlink(rec['state_file'])
    except OSError:
        pass
    state = _park_unpickle(data)
    if state['self_sha256'] != sha(PROVIDER_ENTRYPOINT):
        raise RuntimeError('go-device-worker: run.py changed while the runner was parked')
    return state, rec


def _own_children():
    """this PID's direct children (every thread's list)"""
    kids = set()
    try:
        for task in os.listdir('/proc/self/task'):
            try:
                kids.update(int(x) for x in open('/proc/self/task/%s/children' % task).read().split())
            except OSError:
                pass
    except OSError:
        pass
    return sorted(kids)


def runner_resume_failed(error):
    """#1212 review 2: the runner was execed back but its state cannot be used (missing or changed state file, decoder
    error, run.py or a module changed). It owns the kept darlingserver, the device host and any other child, so it ends
    them as its end of life would (SIGTERM to each child's group, 10 s, then SIGKILL, every one reaped) and writes the final
    receipt (result.json status blocked) into the run directory the record names. Returns the exit status."""
    rec = _RESUME_SEEN.get('rec') or {}
    sys.stderr.write('frostline-resident: the runner cannot resume: %r\n' % (error,))
    sys.stderr.flush()
    kids = _own_children()

    def _signal(pid, sig):
        try:
            if os.getpgid(pid) == pid:
                os.killpg(pid, sig)
            else:
                os.kill(pid, sig)
        except OSError:
            pass
    for pid in kids:
        _signal(pid, signal.SIGTERM)
    left, deadline = set(kids), time.monotonic() + 10
    while left and time.monotonic() < deadline:
        for pid in list(left):
            try:
                if os.waitpid(pid, os.WNOHANG)[0] == pid:
                    left.discard(pid)
            except ChildProcessError:
                left.discard(pid)
        if left:
            time.sleep(0.05)
    for pid in left:
        _signal(pid, signal.SIGKILL)
        try:
            os.waitpid(pid, 0)
        except ChildProcessError:
            pass
    run_dir = rec.get('run_dir')
    if run_dir:
        path = Path(run_dir) / 'result.json'
        try:
            record = json.loads(guest_read(run_dir, path, 64 << 20))
        except (OSError, ValueError):
            record = {}
        record.update(status='blocked', error='go-device-worker resume: %r' % (error,), resume_failed=True,
                      resume_stopped_children=kids, finished_utc=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()))
        try:
            guest_write(run_dir, path, json.dumps(record, separators=(',', ':')) + '\n')
        except OSError as werr:
            sys.stderr.write('frostline-resident: result.json not written: %r\n' % (werr,))
        print(json.dumps({k: record.get(k) for k in ('status', 'error', 'ui_passed')}), flush=True)
    return 1


def _resident_module_any():
    home = os.environ.get('FROSTLINE_HOME') or ''
    spec = importlib.util.spec_from_file_location('frostline_resident_runner', os.path.join(home, 'stack/tools/frostline_resident.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod



def _adopt_server(h, k, run):
    """go-device-worker r2: the darlingserver a parked runner left (the kept one, or its generation's own), as the harness's Server object; its server.log reopened
    by guest_log below the write root RUN (a link or FIFO there is replaced, never appended through)"""
    srv = h.Server.__new__(h.Server)
    srv.exec_dir, srv.prefix, srv.argv = k['exec_dir'], k['prefix'], k['argv']
    srv.proc = _resident_module_any().AdoptedChild(int(k['pid']), pidfd=k['pidfd'])
    srv.log = guest_log(run, Path(k['exec_dir']) / 'server.log')
    return srv


def _resume_command(S, save):
    """main()'s step runner for what is left after the generations (the runtime-after check, a Python step): same record row"""
    LIMITS, record, run = S['LIMITS'], S['record'], S['run']

    def command(name, argv):
        argv = LIMITS + list(map(str, argv))
        if not str(argv[len(LIMITS)]).endswith(('python3', 'python')):
            raise RuntimeError('go-device-worker: a resumed runner runs Python steps only (%s)' % name)
        with (run / (name + '.stdout')).open('xb') as out, (run / (name + '.stderr')).open('xb') as err:
            p = subprocess.run(argv, stdout=out, stderr=err, timeout=90)
        record['steps'].append({'name': name, 'argv': argv, 'exit': p.returncode})
        save()
        if p.returncode:
            raise RuntimeError(name + ' failed')
    return command


def runner_resume_main(state, rec):
    """go-device-worker r2: the runner after the parked Go worker execed it back (same PID): the generation goes on here."""
    global _VERDICTS
    S = dict(state['S'])
    S.get('control') and end_on_term(S['control'], write_pid=False)   # same pid: runner.pid still names it
    for fd in S.get('park_fds') or ():   # adopted as they are: never opened and locked again (that would be a second lock)
        os.set_inheritable(fd, False)
    _VERDICTS = state['verdicts']
    _ARCHIVE_IDS.update(state.get('archive_ids') or {})   # without them no home archived before the park is ever pruned
    if state.get('time_page') is not None:
        TIME_PAGE['page'] = state['time_page']
    record, args, run, prefix = S['record'], S['args'], S['run'], S['prefix']
    secrets_ = S.get('launch_secrets') or {'env': {}, 'args': None, 'redact': []}
    _, shader_inputs_changed, _, save = record_writer(record, args, run, secrets_, lambda: prefix)
    S.update(save=save, shader_inputs_changed=shader_inputs_changed, command=_resume_command(S, save), pending=[], _resume=state)
    if state.get('sleepers') and hasattr(S.get('base_layer_cache'), 'rearm'):   # r3: every way back re-arms them
        S['base_layer_cache'].rearm(state['sleepers'])
    if S.get('control'):
        wake_taken(Path(S['control']))   # whatever woke it: one left behind would wake the next park for nothing
    if rec.get('event') == 'wake':   # as if somebody had just asked for the app: it stays for the relaunch that follows
        state['L']['asked_at'] = time.monotonic()
    if rec.get('event') == 'caches':
        record['runner_park']['cache_saves'] = int(record['runner_park'].get('cache_saves', 0)) + 1
    runner_park_note(S, parked=False, resumed=rec.get('event'), stays='go worker failed: %s' % rec.get('why') if rec.get('event') == 'stay' else None)
    if rec.get('event') == 'stay':
        sys.stderr.write('frostline-resident: runner back in Python: %s\n' % rec.get('why'))
        RUNNER_PARK['latched'] = rec.get('why') or 'stay'   # #1212 review 2: this run stays in Python from here on
    # SIGINT while parked: KeyboardInterrupt, as in the Python wait. #1212 review 2: raised by _generations once the kept
    # server, the device host and the generation are this runner's again (their cleanup is registered), not before.
    S['_interrupt'] = rec.get('event') == 'interrupt'
    try:
        harness_ready(S['h'], run, S['LIMITS'], (record.get('darlingserver_nofile') or {}).get('soft'))
        _generations(S)
    except Exception as e:
        import traceback
        record.update(status='blocked', error=repr(e), traceback=traceback.format_exc()[-6000:])
    finally:
        try:
            _runner_end(S)
        finally:
            signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGINT})
    return 1


def frame_step_fallback(S):
    """frame_step_server's DROP, or None when --frame-step-auto did not add this device's time page"""
    args, record = S.get('args'), S.get('record')
    if (record.get('frame_step_auto') or {}).get('on') is not True or S.get('asked_live'):
        return None
    return lambda: frame_step_drop(args, S.get('env'), record, S.get('control'),
                                   'darlingserver could not map the live time page (exit 70)')


def _generations(S):
    """The relaunch generations and the run's end checks, main() before go-device-worker r2 (S holds main()'s locals)."""
    # go-device-worker r2: main()'s locals the generation loop reads (S); the resume path builds S from the handoff
    INFRA, SRC, additions, app, app_copy, args = S.get('INFRA'), S.get('SRC'), S.get('additions'), S.get('app'), S.get('app_copy'), S.get('args')
    argv, base_layer, base_layer_cache, base_layer_module, bootstrap, build = S.get('argv'), S.get('base_layer'), S.get('base_layer_cache'), S.get('base_layer_module'), S.get('bootstrap'), S.get('build')
    cache_view, command, control, dns_process, dyld_cache, dyld_cache_pending = S.get('cache_view'), S.get('command'), S.get('control'), S.get('dns_process'), S.get('dyld_cache'), S.get('dyld_cache_pending')
    env, generation, geo_dir, guest_policy, guest_roots, h = S.get('env'), S.get('generation'), S.get('geo_dir'), S.get('guest_policy'), S.get('guest_roots'), S.get('h')
    integrity, nonce, plistlib, prefix, receipt, record = S.get('integrity'), S.get('nonce'), S.get('plistlib'), S.get('prefix'), S.get('receipt'), S.get('record')
    relaunch, resource_view, run, save, seeded, servers = S.get('relaunch'), S.get('resource_view'), S.get('run'), S.get('save'), S.get('seeded'), S.get('servers')
    shader_inputs_changed, snapshots, start, users, users_seed = S.get('shader_inputs_changed'), S.get('snapshots'), S.get('start'), S.get('users'), S.get('users_seed')
    verdict_module, view_binding, workspace, xct = S.get('verdict_module'), S.get('view_binding'), S.get('workspace'), S.get('xct')
    displayhost_cache = S.get('displayhost_cache')
    overlay_mode = S.get('overlay_mode', False)
    _cenv = S.get('_cenv') or {}   # lab 3 v193 (Wave 2C): the standby claim reads the child environment
    R = S.get('_resume')   # go-device-worker r2: a runner execed back from the parked Go worker continues this generation
    _resume_held_int = False
    kept_server, lsd_keep = None, None
    server_dead = threading.Event()
    server_death_lock = threading.Lock()
    server_dead_now = None   # #1212 review 4: a resumed runner's synchronous check of its server

    def server_watch(srv):
        # lab 3 v141 (#759): wait on this run's darlingserver (the kept one, or a generation's own); if it exits before
        # the runner stops it, write its wait status and the last server.log / dserver.log lines into the record at once
        # (record['server_death']), print frostline-server-died to the runner's stderr and the run's stderr.log, and end
        # the generation: its app cannot run without the server, and no relaunch is started on a dead server. A record
        # written only at the run's normal end never has it: `frostline down` ends a runner still waiting on its helpers.
        stopping = threading.Event()
        stop = srv.stop
        srv.stop = lambda *a, **k: (stopping.set(), stop(*a, **k))[1]
        sdir = getattr(srv, 'exec_dir', str(run))

        def watch(block=True):
            try:   # WNOWAIT: the exit is seen here and reaped by the server's own Popen (poll/stop) as before
                info = os.waitid(os.P_PID, srv.proc.pid, os.WEXITED | os.WNOWAIT | (0 if block else os.WNOHANG))
            except (OSError, ChildProcessError):
                return
            if stopping.is_set() or info is None:
                return
            with server_death_lock:   # #1212 review 4: the watcher thread and a resumed runner's own check, once
                if server_dead.is_set():
                    return
                _died(info)

        def _died(info):
            status = info.si_status if info.si_code == os.CLD_EXITED else -info.si_status
            death = {'pid': srv.proc.pid, 'exit_status': status, 'exit_signal': None,
                     't_run_s': round(time.monotonic() - start, 3), 'wall': round(time.time(), 3),
                     'generation': generation, 'kept': srv is kept_server, 'app_pid': record['launch'].get('pid'),
                     'teardown': (control / 'teardown').exists(),   # lab 3 v163: the host-owned control folder
                     'log': os.path.join(sdir, 'server.log'),
                     'log_tail': _tail_lines(run, os.path.join(sdir, 'server.log'), lines=64),   # a stack (D202) is up to 48 of them
                     'dserver_log_tail': _tail_lines(guest_root(prefix), os.path.join(prefix, 'private/var/log/dserver.log'))}
            if status < 0:
                try:
                    death['exit_signal'] = signal.Signals(-status).name
                except ValueError:
                    death['exit_signal'] = str(-status)
                death['fatal'] = server_fatal_text(srv.proc.pid, -status, getattr(srv, 'log', None))   # D367: now; a relaunch deletes it
            server_dead.set()
            record['server_death'] = death
            line = 'frostline-server-died pid=%d status=%s signal=%s generation=%d t=%.1fs teardown=%s\n' % (
                death['pid'], status, death['exit_signal'] or '-', generation, death['t_run_s'], death['teardown']) + death.get('fatal', '')
            sys.stderr.write(line)
            sys.stderr.flush()
            try:
                with guest_log(run, run / 'stderr.log') as f:   # SEC-H2: never appended through a guest link
                    f.write(line.encode())
            except OSError:
                pass
            for _ in range(5):   # the main thread may be changing the record; take the snapshot again
                try:
                    save()
                    break
                except (RuntimeError, ValueError):
                    time.sleep(0.05)
            if not death['teardown'] and death['app_pid']:
                try:
                    os.killpg(death['app_pid'], signal.SIGKILL)   # this generation's own session only
                except OSError:
                    pass
                if DEVICE_CURRENT[0] is not None:   # lab 3 v160: by pidfd and verified tree
                    try:
                        DEVICE_CURRENT[0].kill_tree()
                    except Exception:
                        pass
        threading.Thread(target=watch, daemon=True, name='server-watch').start()
        return lambda: watch(block=False)

    device_generation_offset = R['L'].get('device_generation_offset', 0) if R is not None else 0
    device = None   # lab 2 C55
    if R is not None:   # go-device-worker r2: the same darlingserver and device host, still this PID's children
        import atexit
        import socket
        resumed_server = _adopt_server(h, R['server'], run)
        kept_server = resumed_server if R['server']['kept'] else None
        if R['device'] is not None:
            device = _resident_module_any().AdoptedChild(R['device']['pid'], pidfd=R['device']['pidfd'])
            device.channel = socket.socket(fileno=R['device']['fd'])
            os.set_inheritable(R['device']['fd'], False)
            global DEVICE_CHANNEL
            DEVICE_CHANNEL = DEVICE_CHANNEL or load('device_channel', SRC / 'app-runner/device_channel.py')
        S.update(device=device, kept_server=kept_server)
        generation, start = R['L']['generation'], R['L']['start']   # r3 live: the watcher reads them at once on a dead server
        server_dead_now = server_watch(resumed_server)   # lab 3 v141 (#759): a death while parked is recorded now, as the watcher does
        atexit.register(resumed_server.stop)
    elif args.relaunch_requests and args.relaunch_keep_server:
        # canon4.7 P73: one darlingserver for all generations (stopped after the last one, or by run.sh's
        # PID-scoped cleanup if this runner dies first)
        import atexit
        if args.standby_claim:
            STANDBY_BOOT.setdefault('runner_exec', proc_start_wall())
            standby_boot_mark('server_start')
        kept_server = frame_step_server(lambda: guarded_server(h, run, build, prefix), run, prefix, h,
                                        frame_step_fallback(S) if generation == 1 else None).__enter__()
        S['kept_server'] = kept_server
        if args.standby_claim:
            standby_boot_mark('server_up')
        env['__mldr_ptracer'] = ptracer_for(kept_server.proc.pid, build['artifacts'][h.SERVER]['path'])   # lab 3 v166 D253
        server_watch(kept_server)   # lab 3 v141 (#759)
        atexit.register(kept_server.stop)
        record['launch']['kept_server_pid'] = kept_server.proc.pid
        if args.device_host:   # lab 2 C55
            host_argv = argv
            if args.standby_claim:
                profile_exe = str(app_copy / receipt['executable'])
                host_argv = [STANDBY_UNBOUND if str(arg) == profile_exe else arg for arg in argv]
            dcache = [] if overlay_mode or '--allow-output' not in host_argv else indium_cache_grant(   # SEC-3490 F1: host only
                args.device_data, None, args.daemon_indium_cache, INDIUM_CACHE + '-daemon')
            host_argv = [*host_argv[:host_argv.index('--allow-output')], '--allow-output', *dcache, *host_argv[host_argv.index('--allow-output'):]] if dcache else host_argv
            env, dtags = map_fill_device(env, DEVICE_HOST_TAGS, record.get('screen_scale')) if getattr(args, 'map_fill', None) else (env, DEVICE_HOST_TAGS)
            device = device_host_start(run, prefix, host_argv, dict(env, LINUX_DISPLAY_DAEMON_INDIUM_CACHE=dcache[0]) if dcache else env, dtags, record, SRC,
                                       bind=bool(args.standby_claim and standby_generation_supported(SRC)), standby=bool(args.standby_claim))   # lab 3 v194
            S['device'] = device
            integrity['device_session'] = device.pid
            if args.standby_claim:
                standby_boot_mark('device_host_spawned')
    dev_app, dev_exe, dev_registered = None, receipt['executable'], set()   # lab 2 C55: the generation's app
    live_receipts = {str(app.resolve()): receipt}   # lab 4 L4-0140: the receipt each app path was last verified against
    gen_reg_key = None
    if (record.get('lsd_app_store') or {}).get('skip_registration'):   # lab 2 C58: in the kept store
        dev_registered.add(device_reg_key(env, None))
    if R is not None:
        L = R['L']
        dev_app, dev_exe, dev_registered, live_receipts, gen_reg_key = (L['dev_app'], L['dev_exe'], L['dev_registered'],
                                                                         L['live_receipts'], L['gen_reg_key'])
        generation, start, snapshots, servers = L['generation'], L['start'], L['snapshots'], L['servers']
        dyld_cache_pending = L['dyld_cache_pending']
    assert device is not None or not args.device_host, '--device-host needs --relaunch-requests --relaunch-keep-server'
    run_generations, standby_lines, standby_pre = True, [], None
    standby_seed = S.get('standby_seed')
    claim_bound = None
    claim_mark = lambda _name: None   # noqa: E731 - replaced by the claim timeline
    if R is None and args.standby_claim:   # lab 3 v193 (Wave 2C part 1): wait for the claim before generation 1
        assert device is not None, '--standby-claim needs --device-host'
        assert dyld_cache_pending is None, 'a standby needs the admitted shared cache (no prewarm generation)'
        # lab 3 v198: with a bind channel the pre-started generation goes to the device host at once, as generation 1 of a
        # plain launch does (MEASURED v198: the quiet window waited 1.3 s after the last device job had checked in); its
        # R reply is the readiness. Only the no-bind fallback (v193) still waits for the tree to settle.
        if getattr(device, 'bind', None) is not None:
            procs, settle_s = len(descendants(device.pid)), 0.0
        else:
            procs, settle_s = standby_settle(device)
        standby_boot_mark('device_settled')
        sb = record['launch']['standby'] = {'device_host_processes': procs, 'settle_s': settle_s, 'ready_wall': round(time.time(), 3),
                                            'profile_app': str(app.resolve()), 'boot': STANDBY_BOOT}
        # perf-blitz-01 fix b: a claim already here (published while this standby booted) is taken by standby_wait's checks and
        # rename: generation 1 then starts with the claimed app, no empty generation, no bind. A later claim binds as before.
        claim, why = standby_wait(control, device, 0.0, server_dead, None)
        if why != 'bound':
            sb['claimed_before_prestart'] = why == 'claimed'
            standby_generation_end(device, None)   # no generation takes the bind channel
        elif getattr(device, 'bind', None) is not None:   # lab 3 v194 (Wave 2C r2): pre-start generation 1 without an app
            t_gen = time.monotonic()
            sg = sb['generation'] = {'lines': standby_generation_lines(env)}
            sg['log_offset'] = (run / 'stderr.log').stat().st_size
            standby_pre = S['standby_pre'] = device_generation(prefix, device, 1, sg['lines'])
            DEVICE_CURRENT[0] = standby_pre
            standby_boot_mark('generation_started')
            try:
                kind, fields = standby_bind_message(device.bind, 60.0)
                standby_boot_mark('generation_ready_to_bind')
                if (kind != 'R' or len(fields) != 1 or not fields[0].isdigit() or standby_pre.pid is None
                        or pid_identity(SRC).why_refused(int(fields[0]), standby_pre.pid) is not None):
                    raise RuntimeError('the standby generation did not get ready to bind: %r' % ((kind, fields),))
                # perf-blitz-01 fix a: a claim that landed while this generation started is taken here (the long wait's checks and
                # its one rename) and binds at once: no quiet window, no standby.ready
                claim, why = standby_wait(control, device, 0.0, server_dead, None, pre=standby_pre)
                sg['claim_at_ready'] = why == 'claimed'
                # lab 3 v198: R is the generation's own readiness (it waits on the bind channel); a short quiet window only lets
                # the processes it started just before R appear (MEASURED v198: the 1.5 s window ran 1.6 s after R)
                gprocs, gsettle = (standby_settle(device, timeout_s=2.0, quiet_s=STANDBY_SETTLE_AFTER_READY_S) if why == 'bound'
                                   else (len(descendants(device.pid)), 0.0))
                standby_boot_mark('generation_settled')
                sg.update(state='waiting', pid=standby_pre.pid, ready_s=round(time.monotonic() - t_gen, 3), settle_s=gsettle,
                          processes=gprocs)
                procs = gprocs
            except Exception as error:   # noqa: BLE001 - the v193 path: generation 1 starts at the claim
                sg.update(state='fallback', why=repr(error)[:300])
                sg['exit'] = standby_generation_end(device, standby_pre)
                device_generation_offset = 1
                standby_reset_frames(prefix, seeded)
                S.pop('standby_pre', None)
                standby_pre = None
                DEVICE_CURRENT[0] = None
                if device.poll() is not None:
                    raise RuntimeError('the device host ended with the standby generation (%s)' % device.returncode)
        STANDBY_BOOT['mono_wall'] = round(time.time() - time.monotonic(), 6)   # device-host mono_us stamps -> wall
        if why == 'bound':
            standby_boot_mark('ready')
            save()
            tmp = control / ('.' + STANDBY_READY + '.tmp')
            tmp.write_text(json.dumps({'wall': time.time(), 'device_host_pid': device.pid, 'processes': procs}))
            os.rename(tmp, control / STANDBY_READY)
            if geo_dir is not None and args.map_fill:
                sb['map_fill'] = map_fill(users, geo_dir, control, args.runtime_base_layer_receipt)
            claim, why = standby_wait(control, device, max(0.0, args.seconds - (time.monotonic() - start) - 30), server_dead,
                                      _load_watch_module(), pre=standby_pre)
        sb.update(ended=why, end_wall=round(time.time(), 3))
        if claim is None:   # down, the bound or a dead device: no generation ever ran in this launch
            run_generations = False
            if standby_pre is not None:   # lab 3 v194: the standby generation ends without an app
                sb['generation'].update(state='ended unbound', exit=standby_generation_end(device, standby_pre))
                S.pop('standby_pre', None)
                standby_pre = None
                DEVICE_CURRENT[0] = None
        else:
            body = claim['body']
            claim_bound = body.get('claim_bound_end')
            sb['claim_taken_wall'] = round(claim['taken_wall'], 3)
            t_claim = time.monotonic()
            claim_mark = standby_claim_timeline(sb, body, claim['taken_wall'])
            claim_launch_secrets(args, body, S.get('launch_secrets'), record)
            dev_app, rc_claim = relaunch_app_verify(body, record)   # its receipt and every byte, as `up` checks them
            claim_mark('receipt_verified')
            standby_check_cancelled(control)
            live_receipts[dev_app] = rc_claim
            dev_exe, bid = rc_claim['executable'], rc_claim['bundle_id']
            if arguments := standby_claim_arguments(body):
                record['app_arguments_extra'] = arguments
            store = body.get('app_data_store')
            if store and not standby_store_ok(store, bid, workspace.output_root()):
                raise RuntimeError('the claim names an app-data store that is not this device\'s store of %s' % bid)
            restored, home = None, S.pop('standby_home', None)
            icons_fit = icons_claim(args, record, rc_claim, receipt)
            at_home = icons_fit and standby_home_fits(home, body, bid)
            if at_home:   # it has run with this home since its start: nothing to copy, nobody to stop
                restored = home['app_data']
                sb['home'] = 'since the start'
                claim_mark('home_kept')
            elif store:
                sb.setdefault('home_refused', []).extend(standby_prepare_home(guest_root(prefix), standby_seed, receipt['bundle_id'], bid))
                seeded_files = {rel for rel, data in users_seed if data is not None}
                restored = app_data_restore(standby_seed, Path(store), seeded_files, prefix, staged=True,
                                            held=[HELD_CACHES['GeoServices'][1]] if args.map_store else [])
                claim_mark('restore_staged')
            # a home with another app's data or icons, or with what this app has saved over since, always goes
            exchange = not at_home and (not icons_fit or home is not None or restored is not None and restored['restore'] == 'restored')
            if rc_claim != receipt:
                icons_other_app(record, prefix, rc_claim, args.runtime_base_layer)
            if exchange:
                record.pop('icons', None)
                icons_start(args, record, rc_claim, prefix, standby_seed)
            elif record.get('icons'):
                record['icons']['since'] = time.monotonic()
            questions_start(args, record, prefix, standby_seed if exchange else users, dev_app)
            if store:   # the claimed app's own caches take the place of the standby's empty throwaway
                geo_dir = S['geo_dir'] = claim_geo_cache(args, store, geo_dir, control)
                if at_home:
                    sb['geo_cache'] = home.get('geo_cache')
                elif geo_dir is not None:
                    sb['geo_cache'] = geo_caches(standby_seed if exchange else users, geo_dir, base=args.map_store)   # into the home the app runs in
                    claim_mark('geo_cache_seeded')
            lsd_plain = lsd_in = False
            # lab 3 v196: the claimed app's kept LaunchServices store goes in with the frozen tree, so the generation needs no
            # registration helper and no 1 s wait for it (MEASURED v195: lsregister.ready waited_ms=1000 after every bind)
            # The warm phone may have started with the kept store of its own app: then that is in, or another's goes for the plain system store.
            lsd_kept, lsd_was, lsd_pairs = standby_lsd_kept(args, record, dev_app, SRC), record.get('standby_lsd'), None

            def lsd_claims(files):
                return lsd_store_stage(guest_root(prefix), Path(prefix) / 'shared-resources/var/db/lsd', files, '.claim-',
                                       user=not args.guest_root)
            try:
                if lsd_was and lsd_kept and files_state(lsd_kept) == lsd_was['state']:
                    lsd_kept = []
                    dev_registered.add(device_reg_key(env, dev_app))
                    sb['lsd_app_store'] = {'installed': 'since the start'}
                elif lsd_kept:
                    lsd_pairs = lsd_claims(lsd_kept)
                elif lsd_was:
                    lsd_plain = True
            except OSError:   # the cleanup took the kept store away meanwhile: as if none was kept
                lsd_kept, lsd_plain = [], bool(lsd_was)
            if lsd_plain:
                lsd_kept = lsd_store_files(lsd_was['system'])
                lsd_pairs = lsd_claims(lsd_kept) if lsd_kept else None
            if lsd_pairs:
                claim_mark('lsd_store_staged')
            if exchange or lsd_pairs:
                restartable = set(env.get('LINUX_DISPLAY_JOB_RELAUNCH_TAGS', '').split(','))
                identity = pid_identity(SRC)
                log = run / 'stderr.log'
                offset = getattr(guest_lstat(run, log), 'st_size', 0)   # by descriptor, no link followed
                try:
                    jobs, swap_s, lsd_in = standby_exchange_home(users, standby_seed if exchange else None, device, identity,
                                                                 restartable, guest_root(prefix), control, claim_mark, lsd_pairs,
                                                                 claim_bound, S.get('standby_seed_id'))
                finally:
                    for tmp, _live in lsd_pairs or ():
                        guest_unlink(guest_root(prefix), tmp)   # left only when the store did not go in
                sb['home_exchange'] = {'stopped': jobs, 'seconds': swap_s, 'home': exchange}
                if lsd_pairs:
                    sb['lsd_app_store'] = {'installed': lsd_in, 'files': [live.name for _tmp, live in lsd_pairs]}
                    if lsd_in and not lsd_plain:
                        dev_registered.add(device_reg_key(env, dev_app))
                sb['home_exchange']['restarted'] = standby_wait_home_jobs(device, identity, jobs, log, offset)
                claim_mark('jobs_relaunched')
            if store:
                standby_check_cancelled(control)
                record['app_data'] = restored
                guest_write(guest_root(prefix), Path(prefix) / '.frostline-appdata.json', json.dumps(restored) + '\n')
                tmp = control / ('.' + STANDBY_APPDATA + '.tmp')
                tmp.write_text(json.dumps({'store': str(store), 'bundle_id': bid}))
                os.rename(tmp, control / STANDBY_APPDATA)
            if restored is None or restored['restore'] != 'restored':
                sb.setdefault('home_refused', []).extend(standby_prepare_home(guest_root(prefix), users, receipt['bundle_id'], bid))
            guest_rmtree(guest_root(prefix), standby_seed)
            S.pop('standby_seed', None)
            standby_seed = None
            # LaunchServices registers from generation 1. A standby's demand-start lsd may already own the system store.
            orient = launch_orientation(Path(dev_app), os.environ.get('FROSTLINE_LAUNCH_ORIENTATION',
                                        _cenv.get('FROSTLINE_CHILD_ENV_FROSTLINE_LAUNCH_ORIENTATION', '')),
                                        env.get('FROSTLINE_SCREEN_IDIOM', 'phone'))
            if orient['orientation'] != record['launch_orientation']['orientation']:
                standby_lines.append('env\tFROSTLINE_SCENE_INTERFACE_ORIENTATION=%d' % orient['orientation']
                                     if orient['orientation'] != 1 else 'unset\tFROSTLINE_SCENE_INTERFACE_ORIENTATION')
            if 'FROSTLINE_SCENE_ORIENTATIONS' in env:
                standby_lines.append('env\tFROSTLINE_SCENE_ORIENTATIONS=' + listed_orientations(orient))
            record['launch_orientation_claim'] = orient
            if not lsd_kept or lsd_plain and lsd_in:   # not on top of another app's
                sb['lsd_kept_now'] = standby_lsd_keep(args, record, dev_app, SRC, prefix)
            sb.update(app=dev_app, bundle_id=bid, receipt_sha256=body.get('receipt_sha256'), clear_state=bool(body.get('clear_state')),
                      app_data=(record.get('app_data') or {}).get('restore') if store else 'none (ephemeral)',
                      prepare_s=round(time.monotonic() - t_claim, 3))
            claim_mark('prepared')
            save()
    while run_generations:
      server_dir = run if generation == 1 else run / ('server-g%d' % generation)
      if generation > 1:
          guest_mkdir(run, server_dir, exist_ok=True)   # SEC-H2: a link the guest put at server-gN is refused, not followed
      with (KeptServer(kept_server) if kept_server is not None else StartedServer(resumed_server) if R is not None else
            frame_step_server(lambda: guarded_server(h, server_dir, build, prefix), server_dir, prefix, h,
                              frame_step_fallback(S) if generation == 1 else None)) as server:
        if kept_server is None and R is None:
            server_watch(server)   # lab 3 v141 (#759): a generation's own server
        # lab 3 v166 D253: mldr grants ptrace (Yama ptrace_scope 1) only to this darlingserver ("PID:START", checked here
        # and again by mldr; see ptracer_for); it refuses to start otherwise. execve re-adds the variable for every
        # Darwin program the device starts, as for __mldr_sockpath.
        # a resumed runner (go-device-worker r2) adopts the kept server of this runner's lineage: its env already carries the
        # value and control/launch.json already names that server, both set before the park
        if R is None:
            policy = ptrace_policy()   # core-438: refused at Yama 2/3; recorded when there is no protection (none, 0)
            record['launch']['ptrace_scope'] = policy
            if policy != 1:
                err_note = 'frostline-ptrace-policy yama=%s protection=none\n' % ('absent' if policy is None else policy)
                sys.stderr.write(err_note)
            env['__mldr_ptracer'] = ptracer_for(server.proc.pid, build['artifacts'][h.SERVER]['path'])
            # core-438 (re-cut of #1084 on main): `frostline exec` reads its launch keys only from the host-owned
            # control/launch.json (lab 3 v163), written before any server existed; write it again with this generation's
            # checked server, or exec's mldr finds __mldr_ptracer unset and refuses to start
            record['launch']['env'] = env
            control_launch_write(control, record['launch']['argv'], env, args.device_host)
        fresh, log_notes = generation == 1 and device is None and R is None, []   # lab 2 C55: the device host created them (or a parked runner)
        # SEC-H2: reopened O_NOFOLLOW; a link or FIFO the app left at the name is replaced, never appended through
        with guest_log(run, run / 'stdout.log', fresh, log_notes) as out, guest_log(run, run / 'stderr.log', fresh, log_notes) as err, \
                contextlib.suppress(_GraceResume):
            if log_notes:
                record['launch'].setdefault('guest_logs_replaced', []).extend(log_notes)
            if R is not None and R.get('at') == 'grace':   # go-device-worker r4: this generation ended before the park
                if S.pop('_interrupt', False):
                    raise KeyboardInterrupt
                signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGINT})
                raise _GraceResume
            if R is None:
                if generation > 1:
                    err.write(('frostline-relaunch generation=%d request=%s wall=%.3f\n' % (
                        generation, relaunch['request'], time.time())).encode())
                    err.flush()
                prev_request = relaunch['request'] if relaunch else None
                relaunch = None
                gen_start, gen_apps = time.monotonic(), {'apps': [], 'stages': []}
                asked_at, relaunched = gen_start, generation > 1   # when somebody last asked for the app, and how (runner_park_ready)
                policy_offset, policy_checked = err.tell(), bootstrap is None   # lab 3 v161 (#1023 review A)
                if integrity['revoked']:   # lab 4 L4-0048: no generation starts on a revoked input
                    raise RuntimeError('launch input integrity revoked: ' + integrity['revoked'])
                if generation == 1 and dyld_cache_pending is not None:   # lab 4 L4-0066: frostline prewarm
                    try:
                        record['dyld_cache_generation'] = dyld_cache.generate(args.dyld_cache_root, dyld_cache_pending, sha,
                            verdict_module.protected, guest_roots + [Path(prefix)], prefix, cache_view, args.dyld_cache_tools,
                            build['artifacts'][h.MLDR]['path'], env, run / 'dyld-cache-builder.log',
                            lease_fds=S['dyld_cache_leases'])
                        admitted = dyld_cache.admit(args.dyld_cache_root, dyld_cache_pending, sha, verdict_module.protected,
                                                    guest_roots + [Path(prefix)], cache_view, view_binding=view_binding,
                                                    verdict_dir=args.verdict_cache if view_binding else None,
                                                    lease_fds=S['dyld_cache_leases'], view='xct' if getattr(args, 'xct', None) else 'app',
                                                    lock_wait_s=dyld_cache.BUILD_LOCK_WAIT_S)
                        admitted['host_links'] = dyld_cache.link_host(prefix, admitted['directory'])
                        admitted['root_links'] = dyld_cache.link_roots(prefix, cache_view)
                        env['LINUX_CHILD_DYLD_CACHE_DIR'] = '/Volumes/SystemRoot' + admitted['directory']
                        if args.daemon_dyld_cache:   # lab 4 L4-0074
                            env['LINUX_DAEMON_DYLD_CACHE'] = '1'
                        record['dyld_cache'] = dict(admitted, state='admitted', generated=True, daemons=bool(args.daemon_dyld_cache))
                        displayhost_cache(admitted)
                        # lab 4 t95: the digests of the new cache files go to the verdict store now, not at this run's end. The
                        # builder's run ends with its device's `down`, which kills it before that flush, so the first launch after
                        # the cache landed hashed the 3.26 GB again (MEASURED lab 4, 4.37.3: receipt_files_s 18.0 s; a clean lab
                        # launch_start -> darlingserver 44.8 s), and so did the background order pass started beside it.
                        if _VERDICTS is not None:
                            try:
                                _VERDICTS.flush()
                                record['dyld_cache']['verdicts_flushed'] = True
                            except OSError as error:
                                record['verdicts_flush_error'] = repr(error)
                    except Exception as error:   # any failure: this launch runs without a cache
                        import traceback
                        record['dyld_cache'] = dict(record['dyld_cache'], state='generation-failed', reason=repr(error),
                                                    traceback=traceback.format_exc()[-2000:])
                    dyld_cache_pending = None
                    record['launch']['env'] = env
                    save()
                    control_launch_write(control, record['launch']['argv'], env, args.device_host)
                    err.write(('frostline-dyld-cache ' + json.dumps({k: record['dyld_cache'].get(k) for k in ('state', 'key', 'reason')})
                               + '\n').encode())
                    err.flush()
                if generation == 1:   # a seed's system store is kept before generation 1 registers a bundle (lsd_system_store_start)
                    lsd_keep = lsd_system_store_start(record, prefix, env, user=not args.guest_root)
                elif lsd_keep:   # a later generation's helper has no --keep-wait: the keeper ends first
                    lsd_keep[1].set()
                    lsd_keep[0].join(30)
                    lsd_keep = None
                if device is not None:   # lab 2 C55: the device host starts the generation; proc waits for its exit
                    gen_reg_key = device_reg_key(env, dev_app)
                    gen_lines = device_requests(prefix, env, generation, dev_app, dev_registered) + claimed_argument_lines(args, record)
                    gen_lines += relaunch_argument_lines(S, gen_lines)
                    gen_lines += claimed_secret_lines(args, S.get('launch_secrets'))
                    if lsd_keep and generation == 1 and 'unset\tLINUX_DISPLAY_WAIT_READY' not in gen_lines:
                        gen_lines.append('env\tLINUX_DISPLAY_DAEMONS=' + lsd_keep[2])
                    if args.standby_claim:
                        if 'LINUX_DISPLAY_WAIT_READY' in env and 'unset\tLINUX_DISPLAY_WAIT_READY' not in gen_lines:
                            gen_lines.append('env\tLINUX_DISPLAY_WAIT_READY=' + env['LINUX_DISPLAY_WAIT_READY'])
                        if generation == 1:
                            standby_check_cancelled(control)
                            gen_lines += standby_lines
                    gen_lines += early_job_lines(gen_lines, env, record.get('launchd_jobs', {}))
                    proc = None
                    if generation == 1 and standby_pre is not None:   # lab 3 v194 (Wave 2C r2): bind the pre-started generation
                        sg = record['launch']['standby']['generation']
                        bind_lines, why_fresh = standby_bind_lines(gen_lines)
                        if bind_lines is not None and standby_pre.poll() is None:
                            t_bind = time.monotonic()
                            if (S.get('launch_secrets') or {}).get('env'):
                                write_child_env(prefix, S['launch_secrets'])
                            claim_mark('bind_sent')
                            with standby_transition(control, claim_bound):
                                applied, _ = standby_bind_send(device.bind, bind_lines)
                            claim_mark('bind_acknowledged')
                            device.bind.close()
                            device.bind = None
                            proc = standby_pre
                            policy_offset = min(policy_offset, sg.get('log_offset', 0))   # its guest-policy line was logged in the standby
                            sg.update(state='bound', bind_lines=applied, bind_s=round(time.monotonic() - t_bind, 3),
                                      bound_wall=round(time.time(), 3))
                            err.write(('frostline-standby-bind generation=1 pid=%s lines=%d\n' % (proc.pid, applied)).encode())
                            err.flush()
                        else:
                            sg.update(state='fallback at claim', why=why_fresh or 'the standby generation exited (%s)' % standby_pre.returncode,
                                      exit=standby_generation_end(device, standby_pre))
                            device_generation_offset = 1
                            standby_reset_frames(prefix, seeded)
                        S.pop('standby_pre', None)
                        standby_pre = None
                    if proc is None:
                        if generation == 1 and args.standby_claim and (S.get('launch_secrets') or {}).get('env'):   # no reset of frames/ comes after this
                            write_child_env(prefix, S['launch_secrets'])
                        transition = (standby_transition(control, claim_bound)
                                      if generation == 1 and args.standby_claim else contextlib.nullcontext())
                        with transition:
                            proc = device_generation(prefix, device, generation + device_generation_offset, gen_lines)
                    DEVICE_CURRENT[0] = proc
                    record['launch'].setdefault('device_requests', []).append({'generation': generation, 'lines': len(gen_lines),
                                                                               'app': dev_app,
                                                                               'registration_skipped': gen_reg_key in dev_registered})
                else:
                    # metal-16: a launch without DisplayHost hands the --secret-arg values to the app's mldr in this exec only
                    penv, reap_r, reap_w = env if bootstrap is not None else secret_exec_env(env, S.get('launch_secrets')), None, None
                    if lsd_keep and generation == 1:
                        penv = dict(penv, LINUX_DISPLAY_DAEMONS=lsd_keep[2])
                    if bootstrap is not None and args.uis_initialization:   # SEC-2571 N2: stage one's reap pipe, as the device host makes it
                        reap_r, reap_w = os.pipe2(os.O_CLOEXEC | os.O_NONBLOCK)
                        penv = dict(penv, LINUX_DISPLAY_STAGE_REAP_FD=str(reap_w))
                    proc = subprocess.Popen(relaunch_argv(S, argv), stdout=out, stderr=err, cwd=run, start_new_session=True, env=penv,
                                            pass_fds=(reap_w,) if reap_w is not None else ())
                    if reap_w is not None:
                        os.close(reap_w)
                        proc.stage_reap_fd = reap_r
                record['launch']['pid'] = proc.pid
                integrity['app_session'] = proc.pid
                icons_begin(record, generation)
                killed_app, gen_hang = None, False
            else:   # go-device-worker r2: the generation the parked worker watched
                L = R['L']
                prev_request, relaunch, gen_start, gen_apps = L['prev_request'], None, L['gen_start'], L['gen_apps']
                asked_at, relaunched = L.get('asked_at', gen_start), L.get('relaunched', generation > 1)
                policy_offset, policy_checked, killed_app, gen_hang = L['policy_offset'], L['policy_checked'], L['killed_app'], L['gen_hang']
                if device is not None:
                    proc = DEVICE_CHANNEL.DeviceGeneration.adopt(device.channel, device.pid, R['gen']['gen'], R['gen']['pid'], R['gen']['ticks'])
                    DEVICE_CURRENT[0] = proc
                else:   # this runner's own child: the PID stayed, and the pidfd pins it
                    proc = _resident_module_any().AdoptedChild(R['gen']['pid'], pidfd=R['gen']['pidfd'])
                    proc.stage_reap_fd = R['gen']['reap_fd']
                    if proc.stage_reap_fd is not None:
                        os.set_inheritable(proc.stage_reap_fd, False)
                R = None
                if server_dead_now is not None:   # #1212 review 4: a server that died while parked is known before this
                    server_dead_now()             # generation's exit is read (no unrequested-exit grace on a dead server)
                    if server_dead.is_set() and not record['server_death'].get('teardown'):
                        try:
                            proc.kill_tree()
                        except Exception:
                            pass
                _resume_held_int = True   # #1212 review 2: SIGINT stays blocked until the wait below owns everything
            _watch_mod = _load_watch_module()
            _ctl_watch = (_watch_mod.PathWatch([(control, _watch_mod.IN_CREATE | _watch_mod.IN_MOVED_TO)])
                          if args.relaunch_requests and _watch_mod is not None else None)
            _extra_fds, _owned_fds = generation_end_fds(proc)
            try:
             if _resume_held_int:   # #1212 review 2: a SIGINT held across the resume (or the parked one) arrives here
                 _resume_held_int = False
                 if S.pop('_interrupt', False):
                     raise KeyboardInterrupt
                 signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGINT})
             geo_saved = time.monotonic()
             gen_pi = pid_identity(SRC) if args.software_display else None   # SEC-2571 N2: loaded once per watch
             last_pass = time.monotonic()
             while proc.poll() is None and time.monotonic() - start < args.seconds:
                asked_at, last_pass = asked_since_pause(asked_at, last_pass, time.monotonic(), control), time.monotonic()
                if _ctl_watch is not None:
                    _ctl_watch.drain()
                # SEC-2571 N2: the apps this generation ran and their stages, as the kernel places them; recorded at once
                if gen_pi is not None:
                    stage_reap_note(control, generation, gen_pi, Path(prefix) / 'frames/client-pid.txt', proc.pid, gen_apps)
                if geo_dir is not None and (time.monotonic() - geo_saved > 15 or xct and (run / 'xct-stop').exists()):   # a test ends without the end-of-launch save
                    geo_saved = time.monotonic()
                    record['geo_cache_end'] = geo_caches(users, geo_dir, seed=False, dropped=record.setdefault('held_caches_dropped', []))
                if TIME_PAGE.get('page') is not None:   # lab 3 v152 D251: live time-scale switches
                    TIME_PAGE['page'].poll(control, record, err, save, frames=Path(prefix) / 'frames',
                                           alive=lambda p=proc: p.poll() is None)
                if not policy_checked and guest_policy.app_below(guest_root(prefix), Path(prefix) / 'frames/client-pid.txt', proc.pid):
                    policy_checked = True   # lab 3 v161 (#1023 review A): required means kept, or no launch
                    held = guest_policy.display_policy_held(run, run / 'stderr.log', policy_offset, proc.pid,   # #1042 review fix 3
                        0 if not args.uis_initialization else 1)
                    record['launch'].setdefault('guest_policy_held', []).append(dict(held, generation=generation))
                    save()
                    if not held['ok']:
                        raise RuntimeError('guest_child_policy required, generation %d: %s' % (generation, held['why']))
                if xct and (run / 'xct-stop').exists():
                    break
                if args.relaunch_requests and relaunch is None:
                    relaunch = relaunch_take(control)
                    asked_at, relaunched = (time.monotonic(), True) if relaunch else (asked_at, relaunched)
                    if relaunch:
                        room_for_a_start(prefix, generation - 1, record)   # before anything is written for it
                    if relaunch and (relaunch.get('body') or {}).get('app_only') and device is not None:   # lab 4 L4-0141
                        state, rc_new = app_only_start(prefix, relaunch, dev_app or str(app.resolve()), dev_exe, record,
                                                      proc.pid, SRC)
                        relaunch['app_only'] = state
                        if rc_new is not None:
                            live_receipts[str(Path(relaunch['body']['app']).resolve())] = rc_new
                            dev_exe = rc_new['executable']
                        if state != 'requested':
                            err.write(('frostline-app-only %s\n' % state).encode())
                            err.flush()
                    if relaunch and relaunch.get('app_only') != 'requested':
                        relaunch_flush_prefs(prefix, err)   # an app-only relaunch keeps cfprefsd
                        killed_app = relaunch_kill_app(prefix, proc.pid, SRC, record)   # lab 2 C55
                        relaunch['killed_app_pid'] = killed_app
                if relaunch and relaunch.get('app_only') == 'requested':   # lab 4 L4-0141: the same generation goes on
                    done = app_only_poll(prefix, relaunch)
                    if done:
                        record['launch'].setdefault('app_only', []).append(dict(done, request=relaunch['request'],
                            generation=generation, took_s=round(time.time() - relaunch['taken_wall'], 3)))
                        err.write(('frostline-app-only cycle=%s old=%s new=%s request=%s\n' % (
                            done.get('cycle'), done.get('old'), done.get('new'), relaunch['request'])).encode())
                        err.flush()
                        if isinstance(done.get('cycle'), int):   # the evidence of the last three replaced apps stays
                            with contextlib.suppress(OSError):
                                guest_rmtree(guest_root(prefix), Path(prefix) / ('frames/app-only.%d' % (done['cycle'] - 3)))
                        save()
                        relaunch = None
                        time.sleep(0.05)
                        continue
                if generation > 1 and not gen_hang and relaunch is None and time.monotonic() - gen_start > 45 and \
                        not (Path(prefix) / 'frames/client-pid.txt').exists():
                    # a relaunched DisplayHost that hung before spawning the app (c4.6-rl2 gen 10): end it; the
                    # auto-retry below starts the generation once more
                    end_generation(proc, signal.SIGKILL)   # lab 3 v160: a DeviceHost generation by its pidfd
                    gen_hang = True
                if relaunch and not relaunch.get('session_killed') and time.time() - relaunch['taken_wall'] > 20:
                    end_generation(proc, signal.SIGKILL)   # this generation's own session (or verified tree) only
                    relaunch['session_killed'] = True
                if len(snapshots) < 4 and time.monotonic() - start >= (0, 5, 12, 20)[len(snapshots)]:
                    try:
                        observed_pid = proc.pid
                        child_file = Path(prefix) / 'frames/client-pid.txt'
                        PI = pid_identity(SRC)
                        if args.software_display:
                            if not child_file.exists():
                                time.sleep(0.1)
                                continue
                            # lab 3 v163: the receipt is a device-written claim. The maps are copied into the run folder
                            # (device-readable) only for a process the kernel places below this launch's root, read with
                            # its pidfd held; the stage is the app's kernel parent, never provider-stage-pid.txt.
                            observed_pid, maps = PI.read_proc_file(child_file, proc.pid, 'maps')
                            if observed_pid is None:   # no snapshot from this receipt; a stale one is replaced soon
                                refused = record['launch'].setdefault('snapshot_pid_refused', [])
                                if maps not in refused and len(refused) < 8:
                                    refused.append(maps)
                                raise OSError(maps)
                            parent = PI.ppid(observed_pid)
                            if args.uis_initialization:
                                # The provider runs as a second image so its libxpc sees the
                                # registry at initialization; verify the exact two-hop chain.
                                stage = parent
                                stage_parent = PI.ppid(stage)
                                assert stage_parent == proc.pid, 'display client has a different Linux parent chain'   # lab 3 v160: a DeviceHost generation's proc is its kernel-verified leader
                                record['launch']['provider_stage_pid'] = stage
                            else:
                                assert parent == proc.pid, 'display client has a different Linux parent'
                            record['launch']['actual_app_pid'] = observed_pid
                        else:
                            maps = Path('/proc/%d/maps' % observed_pid).read_text()
                        target = run / ('maps-%d.txt' % len(snapshots))
                        snapshot = {'path': str(target), 'sha256': guest_write(run, target, maps), 'tasks': h.snapshot_tasks(observed_pid), 'observed_pid': observed_pid}
                        snapshots.append(snapshot)
                    except OSError:
                        pass
                if icons_due(record, generation) and icons_look(args, record, prefix, users):
                    save()
                if questions_due(args, record, generation) and questions_look(args, record, prefix, users):
                    save()
                if len(snapshots) >= 4 and 'runner_heap_trim_settled' not in record:
                    spill_view_lists_late(record, run, args.full_record)
                if RUNNER_PARK['tried'] != (generation, len(snapshots), policy_checked):   # go-device-worker r2: idle -> Go
                    _why = runner_park_ready(S, locals())
                    if _why is None:
                        RUNNER_PARK['tried'] = (generation, len(snapshots), policy_checked)
                        if _ctl_watch is not None:
                            _ctl_watch.close()
                        _ctl_watch = None
                        for _fd in _owned_fds:
                            os.close(_fd)
                        _extra_fds, _owned_fds = [], []
                        out.flush()
                        err.flush()
                        _why = runner_park(S, locals())
                        _extra_fds, _owned_fds = generation_end_fds(proc)   # still here
                        _ctl_watch = (_watch_mod.PathWatch([(control, _watch_mod.IN_CREATE | _watch_mod.IN_MOVED_TO)])
                                      if args.relaunch_requests and _watch_mod is not None else None)
                        if str(_why).startswith(_park_wait('')):   # it changed in this moment: the next pass looks again
                            RUNNER_PARK['tried'] = None
                    runner_park_stays(S, _why)
                now_m = time.monotonic()
                if len(snapshots) >= 4 and 'runner_heap_trim_settled' not in record:   # the last step of the start: from here the phone rests
                    record['runner_heap_trim_settled'] = release_free_heap()
                if now_m - record.get('_shader_count_saved_at', 0) >= 5.0:
                    record['_shader_count_saved_at'] = now_m
                    if shader_inputs_changed():
                        save()
                        release_free_heap(collect=False)
                wait_s = max(0.0, args.seconds - (now_m - start))
                if relaunch is not None:
                    wait_s = min(wait_s, 0.05)
                elif not policy_checked:
                    wait_s = min(wait_s, 0.1)
                else:
                    if len(snapshots) < 4:
                        wait_s = min(wait_s, max(0.05, (0, 5, 12, 20)[len(snapshots)] - (now_m - start)))
                    if generation > 1 and not gen_hang and not (Path(prefix) / 'frames/client-pid.txt').exists():
                        wait_s = min(wait_s, max(0.1, 45.0 - (now_m - gen_start)))
                    wait_s = min(wait_s, max(0.1, 5.0 - (now_m - record.get('_shader_count_saved_at', 0))))
                    if icons_due(record, generation) or questions_due(args, record, generation):
                        wait_s = min(wait_s, 1.0)
                _wake_fds = _extra_fds + (TIME_PAGE['page'].wake_fds() if TIME_PAGE.get('page') is not None else [])
                if _ctl_watch is not None:
                    _ctl_watch.wait(extra_fds=_wake_fds, armed_timeout=wait_s, unarmed_timeout=0.1)
                elif _wake_fds:   # no folder watch: a live time page's requests are seen by looking
                    _poll_fds(_wake_fds, min(wait_s, 0.1) if args.relaunch_requests or TIME_PAGE.get('page') else wait_s)
                else:
                    time.sleep(min(wait_s, 0.1))
            finally:
                if _ctl_watch is not None:
                    _ctl_watch.close()
                for _fd in _owned_fds:
                    try:
                        os.close(_fd)
                    except OSError:
                        pass
            if proc.poll() is None:
                record['launch']['timed_out'] = True
                end_generation(proc, signal.SIGTERM)
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    end_generation(proc, signal.SIGKILL)
            proc.wait()
            if TIME_PAGE.get('page') is not None:   # lab 3 v185: a take running when the generation ended still replies
                TIME_PAGE['page'].finish(control, record, err, save, why='the launch generation ended (exit %s)' % proc.returncode)
            h.kill_session(proc.pid)
            record['launch'].update(exit=proc.returncode, seconds=time.monotonic()-start, snapshots=snapshots)
            stage_reap_save(control, generation, proc, gen_apps)   # SEC-2571 N2
            record['launch'].setdefault('generations', []).append({
                'generation': generation, 'pid': proc.pid, 'exit': proc.returncode, 'started_s': round(gen_start - start, 3),
                'seconds': round(time.monotonic() - gen_start, 3), 'killed_app_pid': killed_app,
                'relaunch_request': relaunch and relaunch['request'], 'start_hang_killed': gen_hang})
        remove_child_secret_files(prefix)   # metal-16 SEC r2: the generation ended
        grace_R, R = R, None   # go-device-worker r4: set only for a runner resumed in the grace wait below
        if grace_R is None and args.relaunch_requests and relaunch is None and not server_dead.is_set() and relaunch_retry_due(
                control, generation, prev_request, time.monotonic() - gen_start, args.seconds - (time.monotonic() - start)):
            # c4.6-r1/r2: a libxpc trap in the registry reply killed the chain at its start
            relaunch = {'request': 'auto-retry', 'taken_wall': time.time(), 'body': {}}
            record['launch']['generations'][-1]['auto_retry'] = True
        if grace_R is not None or (args.relaunch_requests and relaunch is None and not server_dead.is_set()
                                   and time.monotonic() - start < args.seconds - 60):
            # the app ended without a request (crash or exit): wait 60 s for an agent relaunch request
            grace = grace_R['grace'] if grace_R is not None else time.monotonic() + 60
            # canon4.9 P81: run.sh marks a teardown (frostline down) before it kills the run's processes; the
            # app's death is then not an unrequested exit and the runner does not wait out the 60 s grace
            teardown = control / 'teardown'   # lab 3 v163: run.sh writes it in the host-owned control folder only
            # go-device-worker r4: the grace wait goes on in the Go worker (a relaunch request, the teardown mark, the
            # kept server's death, the grace end or a handed-over check's wake exec back here, which goes on with this
            # same loop). One park per grace: a runner resumed here stays in Python to its end.
            if grace_R is None and relaunch is None and not teardown.exists() and not server_dead.is_set():
                _why = runner_park_ready(S, locals(), grace=True)
                if _why is None:
                    _why = runner_park(S, locals(), grace=grace)
                runner_park_stays(S, _why)
            while relaunch is None and time.monotonic() < grace and not teardown.exists() and not server_dead.is_set():
                time.sleep(0.25)
                relaunch = relaunch_take(control)
            record['launch']['generations'][-1]['unrequested_exit'] = True
        leftover, survivors = [], []
        finished_generation = record['launch']['generations'][-1]
        if relaunch:
            leftover, survivors = relaunch_sweep(prefix, kept_server is None, device.pid if device is not None else None,
                                                  SRC, finished_generation)
        finished_generation['leftover_survivors'] = survivors
        if 'census_unavailable' in finished_generation:
            save()
      if kept_server is None:
          servers.append(server.record)
      if relaunch is None or server_dead.is_set() or time.monotonic() - start >= args.seconds - 30:
          save()
          break
      groot = guest_root(prefix)
      if S.get('prefix_id') is None or prefix_identity(prefix) != S['prefix_id']:   # SEC-H2: the guest replaced its prefix (or it is unknown): no relaunch
          record['launch']['generations'][-1]['relaunch_refused'] = 'the prefix is no longer the directory the run made'
          line = 'frostline-relaunch-refused reason=prefix-replaced generation=%d\n' % (generation + 1)   # REV-2525 F7: autopsy and logs see it
          sys.stderr.write(line)
          sys.stderr.flush()
          with contextlib.suppress(OSError), guest_log(run, run / 'stderr.log') as f:
              f.write(line.encode())
          save()
          break
      if kept_server is None:
          with contextlib.suppress(OSError):
              guest_unlink(groot, Path(prefix) / h.SOCKET)   # the next darlingserver's socket marks it ready
      remove_child_secret_files(prefix)   # metal-16 REV F1: never into frames.gN
      frames_dir = Path(prefix) / 'frames'
      archive_dir(prefix, frames_dir, 'frames.g%d' % generation)   # lab 4 t127 review: noted, so a prune pass checks it is this one
      room_for_a_start(prefix, generation, record)   # also when the app had ended by itself
      guest_mkdir(groot, frames_dir)
      for name, data in seeded.items():   # the runner's own frames/ inputs (status bar host data)
          guest_write(groot, frames_dir / name, data)
      if bootstrap is not None and (S.get('launch_secrets') or {}).get('nonce'):   # metal-16: launcher.c removed the last copy
          write_child_args(prefix, S['launch_secrets'])
      if bootstrap is not None and (S.get('launch_secrets') or {}).get('env'):   # metal-16: and of the --secret-env values
          write_child_env(prefix, S['launch_secrets'])
      for kept in ('appearance', 'posture'):   # lab 2 t135: they belong to the device: the next generation's scene starts in them
          with contextlib.suppress(OSError):
              guest_write(groot, frames_dir / kept, guest_read(groot, Path(prefix) / ('frames.g%d' % generation) / kept, 1 << 16))
      net_carry(groot, Path(prefix) / ('frames.g%d' % generation), frames_dir)
      body = relaunch.get('body') or {}
      if relaunch['request'] != 'auto-retry':   # a start that is tried again is the same start
          S['start_arguments'] = standby_claim_arguments(body)
      if body.get('forget_scene'):
          guest_write(groot, frames_dir / SCENE_FORGET, b'')
      if device is None and not survivors:
          helper, used, lost = 'LINUX_DISPLAY_WAIT_READY' in env, None, False
          with contextlib.suppress(OSError):
              used, lost = lsd_store_again(args, record, app, SRC, prefix, helper)
          if used == 'app' and helper:   # its registration was kept since the launch: on from that store, no helper, no wait (C58)
              env['LINUX_DISPLAY_DAEMONS'] = ':'.join(e for e in env['LINUX_DISPLAY_DAEMONS'].split(':') if '|lsregister|' not in e)
              del env['LINUX_DISPLAY_WAIT_READY']
              record.setdefault('lsd_app_store', {})['used_from_generation'] = generation + 1
          if lost:
              record['launch']['generations'][-1]['lsd_unwritten'] = used or 'none kept'
              with contextlib.suppress(OSError), guest_log(run, run / 'stderr.log') as f:
                  f.write(('frostline-lsd-store unwritten generation=%d next=%s\n' % (generation, used or 'built-anew')).encode())
      if device is not None:   # lab 2 C55: which app the next generation runs, and what this one registered
          try:   # L4-0140: only a finished registration counts (failed=0), under the key the generation started with
              if guest_read(groot, Path(prefix) / ('frames.g%d' % generation) / 'lsregister.ready', 4096).strip() == b'failed=0':
                  # lsd keeps one record per bundle path: this registration replaces any earlier one for the same path
                  dev_registered.difference_update({k for k in dev_registered if k.split('#')[0] == gen_reg_key.split('#')[0]})
                  dev_registered.add(gen_reg_key)
          except OSError:
              pass
          if body.get('app_dir'):   # L4-0140: a staged build (relaunch --app): its receipt and bytes, as `up` checks them
              dev_app, rc_new = relaunch_app_verify(body, record)
              live_receipts[dev_app] = rc_new
              dev_exe = rc_new['executable']
              icons_other_app(record, prefix, rc_new, args.runtime_base_layer)
          elif body.get('app') and Path(body['app']).is_dir() and (Path(body['app']) / 'Info.plist').is_file():
              dev_app = str(Path(body['app']).resolve())
              dev_exe = plistlib.loads((Path(dev_app) / 'Info.plist').read_bytes())['CFBundleExecutable']
              icons_other_app(record, prefix)
      cleared = bool(body.get('clear_state'))
      # canon4.8 P77: reset some home paths to the seed, or start from a prepared tree under RUN (state_from: lab bisect)
      reset = [r for r in (body.get('reset') or []) if isinstance(r, str) and r and not r.startswith('/') and '..' not in Path(r).parts]
      state_from = body.get('state_from')
      if state_from and not cleared:
          copy_state_from(prefix, run, state_from, users, generation)   # lab 4 t127 review: under the prune lock
      elif reset and not cleared:
          aside = Path(prefix) / ('Users/runner.g%d.reset' % generation)
          for r in reset:   # SEC-H2: every step by descriptor below the guest root, no link the app left followed
              cur = users / r
              if guest_lstat(groot, cur) is not None:
                  guest_rename(groot, cur, aside / r, parents=True)
              for rel, data in users_seed:
                  if rel == r or rel.startswith(r.rstrip('/') + '/'):
                      if isinstance(data, str):   # lab 2 C116: a link
                          if not stat.S_ISLNK(getattr(guest_lstat(groot, users / rel), 'st_mode', 0)):
                              guest_symlink(groot, data, users / rel)
                      elif data is None:
                          guest_mkdir(groot, users / rel, parents=True, exist_ok=True)
                      else:
                          guest_write(groot, users / rel, data, parents=True)
          _note_archive(prefix, 'Users/runner.g%d.reset' % generation)   # lab 4 t127 review: the aside a prune pass may remove
      if cleared:
          archive_dir(prefix, users, 'Users/runner.g%d' % generation)
          guest_mkdir(groot, users)
          kept = {**DEVICE_CACHES, **(PERMISSION_ANSWERS if body.get('keep_permissions') is True else {})}
          carried = carry_device_data(prefix, 'Users/runner.g%d' % generation, kept=kept)   # cv-flake-01: the device's data stays; the seed skips it
          for rel, data in users_seed:
              if any(Path(rel).is_relative_to(kept[k]) for k, how in carried.items() if how == 'carried'):
                  continue
              if isinstance(data, str):   # lab 2 C116: a link
                  guest_symlink(groot, data, users / rel)
              elif data is None:
                  guest_mkdir(groot, users / rel, parents=True, exist_ok=True)
              else:
                  guest_write(groot, users / rel, data)
          record['launch']['generations'][-1]['device_data'] = carried
          if geo_dir is not None and (missing := [key for key in DEVICE_CACHES if carried[key] != 'carried']):   # as a launch seeds it
              record['launch']['generations'][-1]['geo_cache'] = geo_caches(users, geo_dir, keys=missing, base=args.map_store)
      forget_voice_load(groot, users)
      if cleared or body.get('app_dir') or body.get('app'):   # an empty tmp folder, or another app with other questions
          questions_start(args, record, prefix, users, dev_app or app)
      record['launch']['generations'][-1].update(leftover_killed=leftover, frames_archive='frames.g%d' % generation,
                                                  seeded=sorted(seeded), cleared_state=cleared,
                                                  reset_paths=reset, state_from=state_from)
      save()
      threading.Thread(target=prune_once_it_stands, args=(prefix, generation), daemon=True).start()   # lab 4 t127
      generation += 1
    if geo_dir is not None:   # lab 2 t147: what geod fetched in this launch becomes the device's copy (tests save no app data)
        record['geo_cache_end'] = geo_caches(users, geo_dir, seed=False, dropped=record.setdefault('held_caches_dropped', []))
    if device is not None and standby_pre is not None:   # lab 3 v194: never bound (an exception before the loop)
        standby_generation_end(device, standby_pre, timeout=5.0)
        S.pop('standby_pre', None)
        standby_pre = None
    if device is not None:   # lab 2 C55: the device host and its jobs end with the launch, before the server
        record['launch']['device_host'].update(stopped=len(device_host_stop(device, prefix)), generations=generation)
        S.pop('device', None)
    if kept_server is not None:
        kept_server.__exit__(None, None, None)
        S.pop('kept_server', None)
        servers.insert(0, dict(kept_server.record, kept_across_generations=generation))
    record['server'] = servers[0]
    record['launch']['servers'] = servers[1:]
    if dns_process is not None:
        dns_sd_end(dns_process, record)
        S['dns_process'] = dns_process = None   # main()'s end-of-life cleanup reads it
    if args.ui_observer:
        native = record['ui_observer']['native']
        assert guest_sha(guest_root(prefix), Path(prefix) / 'bin/LinuxUIObserver.dylib', native['bytes'])[0] == native['sha256']
        # ui_observer.m writes at most ~100 (8 samples x a record, 3 layer images and 2 per window for 3 windows): 256 is the cap
        record['ui_observer']['outputs'] = guest_digests(guest_root(prefix), Path(prefix) / 'frames', 'ui-' + nonce + '-', 4096 * 4096 * 4, 256)
    # lab 4 L4-0140: a live slot (up --dev) holds the build the last relaunch --app verified, so each path is checked against the
    # receipt it was last verified against; a relaunched build at another path is checked too
    live_receipts = locals().get('live_receipts') or {}
    record['app_after'] = verify_app(app, live_receipts.get(str(app.resolve()), receipt))
    record['app_copy_after'] = verify_app(app_copy, live_receipts.get(str(Path(app_copy).resolve()), receipt),
                                          None if app_copy == app else guest_root(prefix))
    for path, rc_live in live_receipts.items():
        if path not in (str(app.resolve()), str(Path(app_copy).resolve())):
            record.setdefault('relaunch_apps_after', {})[path] = verify_app(Path(path), rc_live)
    if args.software_display:
        assert app_copy == app and not app.is_symlink()
        native = record['display_provider']['native']
        assert sha(bootstrap) == native['sha256']   # what ran
        if (record.get('display_provider') or {}).get('artifact_origin') == 'dev-overlay':
            assert guest_sha(guest_root(prefix), Path(prefix) / 'bin/DisplayHost', native['bytes'])[0] == native['sha256']
    if args.uis_initialization:
        # Match display.c's finite emitter: ARM_UIS_EVIDENCE_BOUND=1024 initialization
        # rows plus the independent raw audit message.
        uis_files_max = 1025
        uis_file_bytes_max = 65536 if args.follow_hosted_scene else 16384
        record['uis_initialization']['output_limits'] = {
            'files_max': uis_files_max, 'bytes_per_file_max': uis_file_bytes_max}
        record['uis_initialization']['outputs'] = guest_digests(guest_root(prefix), Path(prefix) / 'frames', 'uis-', uis_file_bytes_max,
                                                                uis_files_max)
        inputs = record['uis_initialization']['framework_inputs']
        if args.runtime_composition is None:   # the cache is read again: the file that was mapped still says what it said
            row = own_cache_row(args, SRC)
            own_cache = load('runtime_own_cache', SRC / 'ui-runtime-inputs/own_cache.py')
            assert inputs == cached_frameworks(own_cache, own_cache.admit(base_layer['root'], row), row, inputs), 'the library cache changed'
        else:
            for framework in inputs.values():
                assert sha(framework['path']) == framework['sha256']
    if record.get('resource_view') and args.textinputui_input is None:
        record['resource_view'] = view_record_after(record['resource_view'], resource_view.after, run, args.full_record)
    if record.get('runtime_additions'):
        record['runtime_additions'] = runtime_additions_after(additions, record['runtime_additions'], prefix)
    if base_layer is not None:
        if args.runtime_base_layer_cache is not None and not overlay_mode:   # canon4.8 P80
            record['runtime_base_layer'] = base_layer_cache.after(base_layer_module, SRC / 'ui-runtime-inputs/base_layer.py',
                                                                  base_layer, args.runtime_base_layer_cache)
        else:
            record['runtime_base_layer'] = base_layer_module.after(base_layer)
    for a in build['artifacts'].values():
        assert sha(a['path']) == a['sha256']
    assert sha(args.core_record) == args.core_sha256
    if args.runtime_composition is not None:   # a runtime that is not composed is its layer, checked above
        command('runtime-after', [os.sys.executable, '-B', '-I', INFRA / 'ui-runtime-inputs/inputs.py',
                                 'verify', '--directory', args.runtime_composition, '--receipt', args.runtime_receipt,
                                 '--out', run / 'runtime-after.json'])
    record['status'] = 'diagnostic-complete-ui-unpassed'


def _runner_end(S):
    """The runner's end of life after the generations, a failure, or a resumed park (main()'s finally before go-device-worker r2)."""
    try:   # metal-16 SEC r2: first, before the device stop (a kill there must not leave them); never skips the steps below
        if S.get('prefix'):
            remove_child_secret_files(S['prefix'])
    except Exception as error:
        S['record'].setdefault('cleanup_errors', []).append('launch secrets files: %r' % (error,))
    record, args, save, SRC, run = S['record'], S['args'], S['save'], S.get('SRC'), S.get('run')
    dns_process, resource_view = S.get('dns_process'), S.get('resource_view')
    if page := TIME_PAGE.pop('page', None):
        try:   # lab 3 v185: an error path that left the generation loop early still answers a running take
            page.finish(S['control'], record, S.get('err') or io.BytesIO(), save, why='the launch stopped (%s)' % record.get('status'))
        except Exception as error:
            record.setdefault('time_scale', {})['finish_error'] = repr(error)[:200]
        page.close()
    device, kept_server = S.get('device'), S.get('kept_server')
    try:
        if device is not None:
            try:
                if getattr(args, 'standby_claim', False):
                    standby_generation_end(device, S.get('standby_pre'), timeout=2.0)
            finally:
                device.channel.close()
                if device.poll() is None:
                    device_host_stop(device, S['prefix'])
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
        record['device_host_cleanup_error'] = repr(error)
    finally:
        if kept_server is not None:
            kept_server.stop()
    if S.get('standby_seed') is not None:
        with contextlib.suppress(OSError):
            guest_rmtree(guest_root(S['prefix']), S['standby_seed'])
    if dns_process is not None and dns_process.poll() is None:
        os.killpg(dns_process.pid, signal.SIGTERM)
        try:
            dns_process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(dns_process.pid, signal.SIGKILL)
            dns_process.wait(timeout=5)
        record.setdefault('dns_sd', {})['stopped_after_error'] = True
    if args.textinputui_input is not None and record.get('resource_view'):
        try:
            assert sha(SRC / 'ui-runtime-inputs/textinputui.py') == record['textinputui_source_sha256'], 'TextInputUI helper changed'
            record['resource_view'] = view_record_after(record['resource_view'], resource_view.after, run, args.full_record)
            record['textinputui_postcheck'] = True
        except Exception as error:
            record.update(status='blocked', textinputui_postcheck=False, textinputui_postcheck_error=repr(error))
    if _VERDICTS is not None:   # lab 4 L4-0047
        try:
            _VERDICTS.flush()
            record['verdicts'] = _VERDICTS.summary()
        except OSError as error:
            record['verdicts_flush_error'] = repr(error)
    finish_view_spill(record, run)   # the file's only reader is done on every path (after() ran, failed, or never got to)
    for fd in S.get('dyld_cache_leases') or ():
        os.close(fd)
    record_unit_cgroup(record)   # CENSUS-fixed-limits rows 9 and 12: the unit's own budget counters, read while it is here
    record['finished_utc'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    save()
    print(json.dumps({k: record.get(k) for k in ('status', 'error', 'ui_passed')}), flush=True)


def main(config=DEFAULT_CONFIG):
    view_channel = None
    if os.environ.pop('FROSTLINE_VIEW_CHANNEL', None) == '1':
        view_channel = os.fdopen(os.dup(0), 'rb')
        with open(os.devnull, 'rb') as null:
            os.dup2(null.fileno(), 0)
    sys.argv[:] = expand_child_env_file(sys.argv)   # lane net-replay r2: before anything reads --child-env
    if '--resume-fd' in sys.argv:   # go-device-worker r2: execed back by the parked Go worker
        # #1212 review 2: the worker execs with SIGINT blocked; it stays blocked (pending) until the resumed wait owns the
        # children, and a state that cannot be used still ends them and writes the final receipt
        signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT})
        try:
            resumed, rec = runner_resume_state()
        except Exception as error:   # noqa: BLE001 - any failure before the state is usable
            return runner_resume_failed(error)
        return runner_resume_main(resumed, rec)
    INFRA, SRC, LAB = config.infrastructure, config.source_root, config.lab_inputs
    standby_boot_mark('runner_main')   # lab 3 v198 (read only by a standby's boot record)
    # lab 3 v176: the shared /frames watch header. Each compile step that includes it names it (-include), so the step's prebuilt key
    # (prebuilt_files: every file the argv names) changes with the header even where the step runs without the -MD list.
    FL_DIR_WATCH_H = SRC / 'arm-iohid-transport/fl_dir_watch.h'
    guest_policy_source = SRC / 'arm-cpu-query/guest_policy.py'
    workspace = load('runtime_workspace', INFRA / 'arm-cpu-query/workspace.py')
    ap = launch_parser(config)
    args = ap.parse_args()
    device_profile = None
    if args.device_profile:
        profiles = load('device_profile', SRC / 'app-runner/device_profile.py')
        try:
            device_profile = profiles.load(args.device_profile)
        except (OSError, ValueError) as e:
            ap.error('--device-profile %s: %s' % (args.device_profile, e))
    guard_guest_launch = args.software_display
    guest_guard = INFRA / 'arm-cpu-query/source_guard.py'
    # lab 2 C16: a demand-only job is a hosted launchd job like any other (prefix /Volumes, SIMULATOR_ARCHS, ...).
    args.launchd_job = list(args.launchd_job) + [j for j in args.launchd_demand_job if j not in args.launchd_job]
    if args.extensionkit_service:   # lab 2 C17: the genuine discovery service replaces the empty-registry STOPGAP
        args.extension_registry = False
    if args.early_hosted_frame_clocks and not args.compose_hosted_scene:
        ap.error('--early-hosted-frame-clocks requires --compose-hosted-scene')
    hosted_frame_offsets = [2, 4, 6, 8, 10, 12, 14, 16, 18, 20, 22, 24, 26, 28, 30, 32, 34, 36, 38, 40, 42, 44, 46, 48, 50, 52, 54, 56, 58, 60, 62, 64, 66, 68, 70, 72, 74, 76, 78, 80, 82, 84, 86, 88, 90, 92, 94, 96, 98, 100, 102, 104, 106, 108, 110, 112, 114, 116, 118, 120, 122, 124, 126, 128, 130, 132, 134, 136, 138, 140, 142, 144, 146, 148, 150, 152, 154, 156, 158, 160, 162, 164, 166, 168, 170, 172, 174, 176, 178, 180, 182, 184, 186, 188, 190, 192, 194, 196, 198, 200, 202, 204, 206, 208, 210, 212, 214, 216, 218, 220, 222, 224, 226, 228, 230, 232, 234, 236, 238, 240, 242, 244, 246, 248, 250, 252, 254, 256, 258, 260, 262, 264, 266, 268, 270, 272, 274, 276, 278, 280, 282, 284, 286, 288, 290, 292, 294, 296, 298, 300, 302, 304, 306, 308, 310, 312, 314, 316, 318, 320, 322, 324, 326, 328, 330, 332, 334, 336, 338, 340, 342, 344, 346, 348, 350, 352, 354, 356, 358, 360, 362, 364, 366, 368, 370, 372, 374, 376, 378, 380, 382, 384, 386, 388, 390, 392, 394, 396, 398, 400, 402, 404, 406, 408, 410, 412, 414, 416, 418, 420, 422, 424, 426, 428, 430, 432, 434, 436, 438, 440, 442, 444, 446, 448, 450, 452, 454, 456, 458, 460, 462, 464, 466, 468, 470, 472, 474, 476, 478, 480, 482, 484, 486, 488, 490, 492, 494, 496, 498, 500, 502, 504, 506, 508, 510, 512, 514, 516, 518, 520, 522, 524, 526, 528, 530, 532, 534, 536, 538, 540, 542, 544, 546, 548, 550, 552, 554, 556, 558, 560, 562, 564, 566, 568, 570, 572, 574, 576, 578, 580, 582, 584, 586, 588, 590] if args.early_hosted_frame_clocks else [300, 420, 540]
    if args.frontboard_host_scene and not args.uis_initialization:
        ap.error('--frontboard-host-scene requires --uis-initialization and unassisted lifecycle; no offscreen delegate-window capture')
    if args.late_ui_observer and (not args.ui_observer or not run_bound_ok(args.seconds)):
        ap.error('--late-ui-observer requires --ui-observer and --seconds 60..86400')
    if args.hid_delivery_transport_refusal and (not args.genuine_ca_server or
            not (1 <= args.seconds <= 90 or (args.late_hosted_frames and run_bound_ok(args.seconds)))):
        ap.error('--hid-delivery-transport-refusal requires --genuine-ca-server and --seconds 1..90, or the late-hosted-frames mode (--seconds 60..86400)')
    if args.hid_tolerant_connections and not (args.hid_delivery_transport_refusal and args.uis_initialization):
        ap.error('--hid-tolerant-connections requires --hid-delivery-transport-refusal and --uis-initialization')
    if args.bks_keyboard_service and not args.hid_delivery_transport_refusal:
        ap.error('--bks-keyboard-service requires --hid-delivery-transport-refusal')
    if args.iohid_transport and not args.genuine_ca_server:
        ap.error('--iohid-transport requires --genuine-ca-server')
    if args.genuine_ca_server and not args.frontboard_host_scene:
        ap.error('--genuine-ca-server requires --frontboard-host-scene')
    if args.first_hosted_frame and not args.genuine_ca_server:
        ap.error('--first-hosted-frame requires --genuine-ca-server')
    if args.late_hosted_frames and (not args.first_hosted_frame or not run_bound_ok(args.seconds)):
        ap.error('--late-hosted-frames requires --first-hosted-frame and --seconds 60..86400')
    if args.follow_hosted_scene and not args.late_hosted_frames:
        ap.error('--follow-hosted-scene requires --late-hosted-frames')
    if args.compose_hosted_scene and not (args.follow_hosted_scene and args.late_hosted_frames and args.first_hosted_frame
                                          and args.genuine_ca_server and run_bound_ok(args.seconds)):
        ap.error('--compose-hosted-scene requires --follow-hosted-scene, --late-hosted-frames, --first-hosted-frame, --genuine-ca-server and --seconds 60..86400')
    if args.uis_initialization and not args.software_display:
        ap.error('--uis-initialization requires --software-display')
    if args.ui_observer and not args.software_display:
        ap.error('UI observation requires the child-only software-display launcher')
    if (args.font_input is None) != (args.font_receipt is None):
        ap.error('font directory and receipt are required together')
    if (args.extra_font_input is None) != (args.extra_font_receipt is None):
        ap.error('extra-font directory and receipt are required together')
    if args.extra_font_input is not None and args.font_input is None:
        ap.error('extra fonts require the font resource view')
    if (args.glyph_input is None) != (args.glyph_receipt is None):
        ap.error('glyph directory and receipt are required together')
    if args.glyph_input is not None and args.font_input is None:
        ap.error('glyph resources require the font resource view')
    if (args.icu_input is None) != (args.icu_receipt is None):
        ap.error('ICU directory and receipt are required together')
    if args.icu_input is not None and args.font_input is None:
        ap.error('ICU data requires the font resource view')
    if (args.textinputui_input is None) != (args.textinputui_receipt is None):
        ap.error('TextInputUI directory and receipt are required together')
    if args.textinputui_input is not None and args.font_input is None:
        ap.error('TextInputUI requires the font resource view')
    if (args.runtime_additions is None) != (args.runtime_additions_receipt is None):
        ap.error('runtime additions directory and receipt are required together')
    if (args.runtime_base_layer is None) != (args.runtime_base_layer_receipt is None):
        ap.error('runtime base layer directory and receipt are required together')
    if args.runtime_base_layer is not None and args.font_input is None:
        ap.error('the runtime base layer requires the font resource view')
    if (args.runtime_composition is None) != (args.runtime_receipt is None):
        ap.error('composed runtime directory and receipt are required together')
    own_row = own_cache_row(args, SRC) if args.runtime_composition is None else None
    if args.runtime_composition is None and own_row is None:
        ap.error('--runtime-composition and --runtime-receipt are required: only a runtime that brings its own library cache runs without')
    if (args.language is None) != (args.locale is None):
        ap.error('language and locale are required together')
    dns_args = (args.dns_sd_build, args.dns_sd_sha256, args.dns_sd_serve, args.dns_sd_serve_sha256)
    if any(v is not None for v in dns_args) and not all(v is not None for v in dns_args):
        ap.error('DNS-SD build, its hash, serve wrapper and its hash are required together')
    if args.dns_sd_build is not None and not args.software_display:
        ap.error('the private DNS-SD endpoint requires the child-only software-display launcher')
    if args.language is not None and not all(re.fullmatch(r'[A-Za-z0-9_-]{1,32}', v) for v in (args.language, args.locale)):
        ap.error('language and locale must be bounded identifiers')
    if (args.device_language is None) != (args.device_locale is None):
        ap.error('device language and device locale are required together')
    if args.device_language is not None and not all(re.fullmatch(r'[A-Za-z0-9_-]{1,32}', v) for v in (args.device_language, args.device_locale)):
        ap.error('device language and device locale must be bounded identifiers')
    # Finite observation window. 360s lets a real ~70MB dev bundle cross the
    # measured ~0.16MiB/s packager forward (compressed); h83 finished that download
    # about 290s in, so an explicit 600s run observes what follows it.
    # 1380 s: the 20-minute agent session (lab 2 soak); every 600 s mode also admits it. canon4.6: 3600 s, the 60-minute
    # agent session (lab 3 verdict21 soak length).
    assert 1 <= args.seconds <= 86400   # canon4.25 goal 6: 86400 = frostline up --exec-host; canon4.37.5: any bound up to it (#686)
    args.cpu_list = args.cpu_list or ','.join(str(c) for c in sorted(os.sched_getaffinity(0)))   # canon4.11 P118
    LIMITS, APP_LIMITS = launch_limits(args.cpu_list, config.app_nofile)
    os.environ['FROSTLINE_APP_CPUS'] = args.cpu_list   # helpers (DNS-SD serve) use the same set
    assert platform.system() == 'Linux' and platform.machine() == 'aarch64'
    os.umask(0o077)
    preparation_started = time.monotonic()
    def preparation_stage(name):
        print('frostline-preparation ' + json.dumps({'stage': name, 'elapsed_s': round(time.monotonic() - preparation_started, 6)}), file=sys.stderr, flush=True)
    expected_overlay = os.environ.get('FROSTLINE_DEV_OVERLAY_EXPECTED')
    if (expected_overlay is not None) != (args.dev_overlay_snapshot is not None):
        raise RuntimeError('overlay snapshot missing from worker handoff or not requested')
    overlay_mode = expected_overlay is not None
    if overlay_mode:
        args.app_data_store = args.geo_cache_dir = args.lsd_system_store = args.device_identifiers = None
        args.compile_cache = None
        args.stable_simulator_root = False
    msl_requests = None
    if args.msl_cache:   # lab 3 v46 L3-0268: the only part of the flmslc cache the device may write
        if not guard_guest_launch:
            raise SystemExit('--msl-cache needs the guest write guard (--software-display): flmslc trusts nothing the device can write')
        msl_requests = msl_request_folder(args.msl_cache, workspace.output_root())
    applied_overlays = {}
    global _VERDICTS
    verdict_module = None
    if args.verdict_cache is not None:   # lab 4 L4-0047
        verdict_module = load('runtime_verdicts', SRC / 'ui-runtime-inputs/verdicts.py')
        out_root = workspace.output_root()
        # Every root a launch can grant the guest (source_guard --allow-output: run directories, tmp, dn-* namespaces).
        guest_roots = [out_root / 'tmp', out_root / 'launch', out_root / 'arm-dnssd'] + \
            [p for p in (out_root.iterdir() if out_root.is_dir() else []) if re.fullmatch(r'dn-[0-9a-f]{8}', p.name)]
        store = verdict_module.Store(args.verdict_cache, guest_roots, read_only=overlay_mode)
        try:
            rel = args.verdict_cache.resolve().relative_to(out_root.resolve())
            if rel.parts and re.fullmatch(r'dn-[0-9a-f]{8}', rel.parts[0]):
                store.enabled, store.reason = False, 'verdict store inside a launch namespace'
        except ValueError:
            pass
        _VERDICTS = store
    else:
        guest_roots = []
    runtime_walk = runtime_walk_start(args, _VERDICTS, verdict_module)
    # lab 4 L4-0048: the base layer may be held in custody (no walk); a stopped integrity check stops the app.
    integrity = {'revoked': None, 'app_session': None}

    revoke = IntegrityRevoke(integrity, None)   # go-device-worker r3: an object, so a parked runner hands it over; record below
    early_layer_cache = None
    if args.runtime_base_layer is not None and args.runtime_base_layer_cache is not None:   # canon4.9 P84: fingerprint in parallel
        early_layer_cache = load('runtime_base_layer_cache', SRC / 'ui-runtime-inputs/base_layer_cache.py')
        custody_possible = (_VERDICTS is not None and _VERDICTS.enabled and hasattr(early_layer_cache, 'custody_verify')
                            and early_layer_cache._custody_path(args.verdict_cache, args.runtime_base_layer_receipt).is_file())
        if not custody_possible:   # lab 4 L4-0048: a custody hit needs no walk, so prefetch only when it cannot hit
            early_layer_cache.prefetch(args.runtime_base_layer)
    # lab 3 v163: the control folder is host-owned, outside every guest write root; launch.py made both before the tree started
    run, control = run_folders_check(workspace.output_root(), args.run_name)
    runner_lock = take_runner_lock(run)
    end_on_term(control)
    print(str(run), flush=True)
    record = {'kind': 'linux-app-launch-diagnostic', 'ui_passed': False,
              'source_commit': os.environ.get('FROSTLINE_PROVIDER_HEAD') or subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=INFRA / 'app-runner').decode().strip(),   # P99
              'source_sha256': sha(Path(__file__).resolve()), 'ui_source_root': str(SRC), 'steps': [],
              'control_dir': str(control)}
    # lab 4 L4-0099: the CPUs every step and the app ran on, and the CPU count the pools are sized to
    revoke.record = record
    n_cpus = sum(int(b or a) - int(a) + 1 for a, _, b in (part.partition('-') for part in LIMITS[2].split(',')))   # canon4.14: "4-7" = 4
    pool_cpus = min(args.cpu_budget, n_cpus) if args.cpu_budget > 0 else n_cpus
    record['cpu_list'] = {'arg': args.cpu_list, 'cpus': LIMITS[2], 'cpu_budget': args.cpu_budget, 'pool_cpus': pool_cpus}

    launch_secrets = {'env': {}, 'args': None, 'redact': [], 'secret_args': {}, 'net_fakes': None}
    if getattr(args, 'launch_secrets', None):   # canon4.26 goal 2: read once, then the file goes
        body = read_launch_secrets(args.launch_secrets)
        launch_secrets = parse_launch_secrets(body)
        record['launch_secrets'] = launch_secrets_summary(body, launch_secrets)
        APP_LIMITS = app_limits_for(APP_LIMITS, launch_secrets)   # metal-16 SEC L3: no core file
        record['launch_secrets']['core_limit'] = 0 if '--core=0' in APP_LIMITS else None

    compact, shader_inputs_changed, shader_counts, save = record_writer(record, args, run, launch_secrets, lambda: prefix)

    pool = None
    if args.compile_cache:   # canon4.6: up to 4 compile steps at once
        import concurrent.futures
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=4)
    pending = []

    def barrier():
        # canon4.6: every pending compile finishes (and its step row is final) before any other step reads its object.
        if not pending:
            return
        failed = None
        while pending:
            try:
                pending.pop(0).result()
            except RuntimeError as error:
                failed = failed or error
        save()
        if failed:
            raise failed

    def command(name, argv):
        argv = LIMITS + list(map(str, argv))
        # ld -S: no debug map. Without it ld64 writes each object's path and mtime (N_OSO stabs) into the output, so the same
        # link recorded in two runs gave two different dylibs (11 of the store's 22 link steps; the kit's prebuilt bytes then
        # moved with every re-record). -S keeps the symbol table (nm -m identical) and nothing reads the debug map: the objects
        # it points at are deleted with the run folder. Release-driver round 4, MEASURED on 19 of the 22 (2026-11-20,
        # canon/valtools/release-driver/kitrepro/linkproof.py). Before the replay/record split: key, store and replay all carry it.
        if str(argv[len(LIMITS)]).endswith('-ld') and '-S' not in argv:
            argv.insert(len(LIMITS) + 1, '-S')
        argv[len(LIMITS) + 1:len(LIMITS) + 1] = ['-ffile-prefix-map=%s=%s' % (native, h.NATIVE_BUILD)] if str(argv[len(LIMITS)]).endswith('clang') and '-c' in argv else []   # debug info names the lane, not this box's folder
        if args.prebuilt_store is not None and not str(argv[len(LIMITS)]).endswith(('python3', 'python')):   # canon4.10 P99
            key = prebuilt_replay(name, argv[len(LIMITS):])   # no barrier/save per step: replay is in order and synchronous
            record['steps'].append({'name': name, 'argv': argv, 'exit': 0, 'prebuilt': key})
            return
        cache = args.compile_cache
        if cache and '-c' in argv and '-o' in argv and str(argv[len(LIMITS)]).endswith('clang'):
            if pool is not None:
                slot = len(record['steps'])
                record['steps'].append({'name': name, 'pending': True})
                pending.append(pool.submit(cached_compile, name, argv, cache, slot))
                return
            return cached_compile(name, argv, cache)
        barrier()
        # lab 2 C58 link: links through the compile cache (MEASURED t20 exec trace: a services cold launch ran 5 uncached links,
        # ~0.5 s each, one after another before darlingserver started)
        if cache and '-o' in argv and str(argv[len(LIMITS)]).endswith('-ld') and cached_link(name, argv, cache):
            return
        with (run / (name + '.stdout')).open('xb') as out, (run / (name + '.stderr')).open('xb') as err:
            p = subprocess.run(argv, stdout=out, stderr=err, timeout=90)
        record['steps'].append({'name': name, 'argv': argv, 'exit': p.returncode})
        save()
        if p.returncode:
            raise RuntimeError(name + ' failed')
        if args.prebuilt_record is not None and not str(argv[len(LIMITS)]).endswith(('python3', 'python')):   # canon4.10 P99
            prebuilt_store_step(name, argv[len(LIMITS):])

    # canon4.10 P99: key = sha256(name, argv with the run dir, provider tree, Skia include tree and compiler lane (<NATIVE_BUILD>,
    # never opened on replay) normalised, sha256 of each provider/run file it names or reads per -MD); outputs kept byte for byte.
    named = prebuilt_roots(run, SRC)   # once a launch: 96 steps ask 4,500 times
    rnskia = [] if args.rnskia_include is None else [(str(args.rnskia_include), '<RNSKIA>'),
                                                     (str(Path(args.rnskia_include).parent.parent), '<RNSKIAROOT>')]
    index = cache(lambda store: json.loads((store / 'index.json').read_text()))

    def prebuilt_norm(argv):
        out = []
        for a in argv:
            a = prebuilt_norm_arg(a, named).replace(native, h.NATIVE_BUILD)   # keys name the lane, not its folder
            for folder, mark in rnskia:
                a = a.replace(folder, mark)
            out.append(a)
        return out

    def prebuilt_files(argv, deps=()):
        names = set()
        outs = {argv[i + 1] for i, x in enumerate(argv[:-1]) if x == '-o'}   # the step's own outputs are not inputs
        for a in [x for x in list(argv) + list(deps) if x not in outs]:
            for root in [r for r, _ in named]:
                if a.startswith(root + '/') and os.path.isfile(a):
                    names.add(a)
        return sorted(names)

    def prebuilt_key(name, normed, files):   # NORMED: the step's arguments, normalised
        h = hashlib.sha256(json.dumps([name, normed]).encode())
        for f in files:
            h.update(('%s %s\n' % (prebuilt_norm([f])[0], sha(f))).encode())
        return h.hexdigest()

    def prebuilt_outputs(argv):
        return [Path(argv[i + 1]) for i, a in enumerate(argv[:-1]) if a == '-o']

    prebuilt_links = record['prebuilt_links'] = {'linked': 0, 'copied': 0, 'linked_bytes': 0}   # lab 4 L4-0133

    def prebuilt_link(src, out, mode):
        """lab 4 L4-0133: a replayed output is a symlink to its store entry instead of a copy (~9 MB per launch written to the
        run record before: 48 steps' objects and the link outputs the runner then copies into the prefix). Only where nothing
        can write through it: the entry is not writable by this process (an installed kit: root-owned, read-only), it is a
        regular file with the recorded owner read and execute bits (the kit's own modes are 0644/0755, the entry's 0600/0700), and no output exists yet. Every reader (the next step's
        key, its linker on a miss, the prefix copies, describe_fixture) follows the link; the entry's sha256 was checked
        above, and the user cannot change it after. FROSTLINE_PREBUILT_LINK=off copies as before."""
        try:
            if os.path.islink(out):   # never copy through an earlier link into the store
                os.unlink(out)
            if os.environ.get('FROSTLINE_PREBUILT_LINK', 'on') == 'off':
                return False
            st = os.stat(src)
            if not stat.S_ISREG(st.st_mode) or os.access(src, os.W_OK) or \
                    stat.S_IMODE(st.st_mode) & 0o500 != mode & 0o500 or os.path.lexists(out):
                prebuilt_links['copied'] += 1
                return False
            os.symlink(os.path.realpath(src), out)
        except OSError:
            prebuilt_links['copied'] += 1
            return False
        prebuilt_links['linked'] += 1
        prebuilt_links['linked_bytes'] += st.st_size
        return True

    def prebuilt_replay(name, argv):
        store = args.prebuilt_store
        normed = prebuilt_norm(argv)
        cands = index(store).get(name + ' ' + hashlib.sha256(json.dumps(normed).encode()).hexdigest(), [])
        for key in cands:
            meta = json.loads((store / key / 'meta.json').read_text())
            files = [prebuilt_unnorm_arg(a, named) for a in meta['files']]
            if all(os.path.isfile(f) for f in files) and prebuilt_key(name, normed, files) == key:
                for i, out in enumerate(prebuilt_outputs(argv)):
                    src = store / key / ('out%d' % i)
                    assert sha(src) == meta['outputs'][i]['sha256'], 'prebuilt output differs from its entry'
                    if not prebuilt_link(src, out, meta['outputs'][i]['mode']):
                        shutil.copyfile(src, out)
                        os.chmod(out, meta['outputs'][i]['mode'])
                (run / (name + '.stdout')).write_bytes(b'')
                (run / (name + '.stderr')).write_text(meta.get('stderr', ''))
                return key
        labels = sorted({l for v in index(store).values() for k in v for l in json.loads((store / k / 'meta.json').read_text()).get('labels', [])
                         if json.loads((store / k / 'meta.json').read_text()).get('name') == name}) if cands is not None else []
        raise RuntimeError('%s: no prebuilt entry for this launch configuration. This kit recorded %s for the variants: %s. '
                           'Launch with one of those (frostline up --variant ...), or rebuild the kit on a box with the toolchain and '
                           'the iPhoneSimulator SDK (stack/kit/build.sh records every documented variant).'
                           % (name, name, ', '.join(labels) or 'none'))

    def prebuilt_store_step(name, argv, deps=()):
        rec = args.prebuilt_record
        files = prebuilt_files(argv, deps)
        key = prebuilt_key(name, prebuilt_norm(argv), files)
        d = rec / key
        label = args.prebuilt_label or 'default'
        if (d / 'meta.json').exists():   # canon4.11 P118: one entry, every label that used it
            meta = json.loads((d / 'meta.json').read_text())
            if label not in meta.setdefault('labels', []):
                meta['labels'].append(label)
                (d / 'meta.json').write_text(json.dumps(meta, indent=1))
            return
        tmp = rec / ('.%s.%d.tmp' % (key, os.getpid()))
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        outs = []
        for i, out in enumerate(prebuilt_outputs(argv)):
            shutil.copyfile(out, tmp / ('out%d' % i))
            outs.append({'path': prebuilt_norm([str(out)])[0], 'sha256': sha(out), 'mode': stat.S_IMODE(out.stat().st_mode)})
        (tmp / 'meta.json').write_text(json.dumps({'name': name, 'argv': prebuilt_norm(argv),
            'lookup': name + ' ' + hashlib.sha256(json.dumps(prebuilt_norm(argv)).encode()).hexdigest(),
            'files': prebuilt_norm(files), 'outputs': outs, 'labels': [label],
            'stderr': (run / (name + '.stderr')).read_text(errors='replace') if (run / (name + '.stderr')).exists() else ''}, indent=1))
        try:
            os.rename(tmp, d)
        except OSError:
            shutil.rmtree(tmp, ignore_errors=True)

    def cached_link(name, argv, cache):
        """lab 2 C58: True when the link's output came from the cache; on a miss the link runs (command) and is stored after"""
        out = Path(argv[argv.index('-o') + 1])
        tool = argv[len(LIMITS)]
        norm = [a.replace(str(run), '<RUN>') for a in argv]
        files = sorted({a for a in argv[len(LIMITS) + 1:] if a != str(out) and os.path.isfile(a)})
        key = hashlib.sha256(json.dumps(['link/1', norm, cc_sha(tool), [(f.replace(str(run), '<RUN>'), sha(f)) for f in files]]).encode()).hexdigest()
        entry, cout = cache / (key + '.link.json'), cache / (key + '.link')
        try:
            meta = json.loads(entry.read_text())
            if sha(cout) == meta['output_sha256']:
                shutil.copyfile(cout, out)
                os.chmod(out, meta['mode'])
                (run / (name + '.stdout')).write_bytes(b'')
                (run / (name + '.stderr')).write_text(meta.get('stderr', ''))
                record['steps'].append({'name': name, 'argv': argv, 'exit': 0, 'link_cache': key, 'cache': 'hit', 'output_sha256': meta['output_sha256']})
                save()
                if args.prebuilt_record is not None:   # canon4.10 P99
                    prebuilt_store_step(name, argv[len(LIMITS):])
                return True
        except (OSError, ValueError, KeyError, TypeError):
            pass
        with (run / (name + '.stdout')).open('xb') as o, (run / (name + '.stderr')).open('xb') as e:
            p = subprocess.run(argv, stdout=o, stderr=e, timeout=90)
        record['steps'].append({'name': name, 'argv': argv, 'exit': p.returncode, 'link_cache': key, 'cache': 'miss'})
        save()
        if p.returncode:
            raise RuntimeError(name + ' failed')
        if args.prebuilt_record is not None:   # canon4.10 P99
            prebuilt_store_step(name, argv[len(LIMITS):])
        try:
            cache.mkdir(parents=True, exist_ok=True)
            tmp = cache / ('.%s.%d.ltmp' % (key, os.getpid()))
            shutil.copyfile(out, tmp); os.rename(tmp, cout)
            tmp.write_text(json.dumps({'argv': norm, 'output_sha256': sha(out), 'mode': stat.S_IMODE(out.stat().st_mode),
                                       'stderr': (run / (name + '.stderr')).read_text(errors='replace')}))
            os.rename(tmp, entry)
        except OSError as error:
            record['steps'][-1]['cache_store_error'] = repr(error)
        return True

    def cached_compile(name, argv, cache, slot=None):
        def put(row):
            # canon4.6: a pooled step fills its own row (the main thread saves at the barrier)
            if slot is None:
                record['steps'].append(row)
                save()
            else:
                record['steps'][slot] = row
        c = len(argv) - 1 - argv[::-1].index('-c')   # the compiler's -c (taskset has one too)
        argv = argv[:c] + [CC_DEBUG_DIR] + argv[c:]
        obj = Path(argv[argv.index('-o') + 1])
        norm = [a.replace(str(run), '<RUN>') for a in argv]
        key = hashlib.sha256(json.dumps([norm, cc_sha(argv[len(LIMITS)])]).encode()).hexdigest()
        entry, cobj = cache / (key + '.json'), cache / (key + '.o')
        step = {'name': name, 'argv': argv, 'compile_cache': key}
        try:
            meta = json.loads(entry.read_text())
            if all(cc_sha(path) == digest for path, digest in meta['inputs'].items()) and sha(cobj) == meta['object_sha256']:
                shutil.copyfile(cobj, obj)
                (run / (name + '.stdout')).write_bytes(b'')
                (run / (name + '.stderr')).write_text(meta.get('stderr', ''))
                put(dict(step, exit=0, cache='hit', object_sha256=meta['object_sha256']))
                if args.prebuilt_record is not None:   # canon4.10 P99 (argv without the debug dir: as command() saw it)
                    prebuilt_store_step(name, argv[len(LIMITS):c] + argv[c + 1:], meta['inputs'].keys())
                return
        except (OSError, ValueError, KeyError, TypeError):
            pass
        depfile = run / (name + '.d')
        with (run / (name + '.stdout')).open('xb') as out, (run / (name + '.stderr')).open('xb') as err:
            p = subprocess.run(argv + ['-MD', '-MF', str(depfile)], stdout=out, stderr=err, timeout=90)
        put(dict(step, exit=p.returncode, cache='miss'))
        if p.returncode:
            raise RuntimeError(name + ' failed')
        if args.prebuilt_record is not None:   # canon4.10 P99
            prebuilt_store_step(name, argv[len(LIMITS):c] + argv[c + 1:], cc_deps(depfile))
        try:
            cache.mkdir(parents=True, exist_ok=True)
            meta = {'argv': norm, 'inputs': {d: cc_sha(d) for d in cc_deps(depfile)}, 'object_sha256': sha(obj),
                    'stderr': (run / (name + '.stderr')).read_text(errors='replace')}
            tmp = cache / ('.%s.%d.tmp' % (key, os.getpid()))
            shutil.copyfile(obj, tmp); os.rename(tmp, cobj)
            tmp.with_suffix('.json').write_text(json.dumps(meta)); os.rename(tmp.with_suffix('.json'), entry)
        except OSError as error:
            record['steps'][-1]['cache_store_error'] = repr(error)

    overlay = overlay_doc = None
    overlay_paths = {}
    try:
        check_secret_args_size(launch_secrets)   # metal-16 REV F3: launcher.c's limits, before anything is built or run
        check_secret_env_names(launch_secrets)   # SEC-2490 INFO-3: no __mldr_* through --secret-env
        if args.dev_overlay_snapshot is not None:
            kit_home = os.environ.get('FROSTLINE_HOME')
            if not kit_home or not Path(kit_home).is_absolute():
                raise RuntimeError('--dev-overlay requires an installed kit')
            kit = Path(kit_home)
            overlay = load('frostline_dev_overlay', kit / 'stack/tools/frostline_overlay.py')
            overlay.require_local(True,
                                  background=bool(args.prebuilt_record or args.dyld_cache_generate or getattr(args, 'xct', None)))
            kit_content = json.loads((kit / 'stack/KIT-FILES.json').read_text())['content_sha256']
            overlay.require_controller_snapshot(Path.cwd(), args.dev_overlay_snapshot,
                                                Path(os.environ['FROSTLINE_STATE']))
            overlay_doc = overlay.read_snapshot(args.dev_overlay_snapshot, kit_content)
            if overlay_doc['artifacts'] != json.loads(expected_overlay):
                raise overlay.Refused('overlay snapshot does not match the requested artifacts')
            artifact_flags = {'display_host': args.software_display, 'ui_observer': args.ui_observer,
                              'indium_metal': args.indium_metal or args.webgl}
            # Individual helper conditions are evaluated at their normal install sites below.
            for role in overlay.ROLES.keys() - artifact_flags.keys():
                artifact_flags[role] = args.software_display
            macho = load('overlay_macho', INFRA / 'arm-bootstrap/macho.py')
            overlay_paths = overlay.validate_images(args.dev_overlay_snapshot, overlay_doc, artifact_flags, macho)
            record['dev_overlay'] = overlay_doc
        try:   # canon4.33 goal 3: parallel cold-cache prefetch of the trees preparation walks (FROSTLINE_COLD_PREFETCH=0 = off)
            walked = None if runtime_walk is None else (args.runtime_composition, runtime_walk.ended)
            roots = [(args.runtime_composition, False)] if args.runtime_composition is not None and not walked else []   # else: early_layer_cache's own
            if args.runtime_additions is not None:
                roots.append((args.runtime_additions, True))
            roots.append((args.app_directory, False))
            if getattr(args, 'app_data_store', None):
                roots.append((Path(args.app_data_store) / 'home', False))
            record['cold_prefetch'] = cold_prefetch([(r, a) for r, a in roots if os.path.isdir(r)], walked=walked)
        except Exception as error:   # never fail a launch for a prefetch
            record['cold_prefetch'] = {'error': repr(error)[:200]}
        assert sha(args.core_record) == args.core_sha256
        core = json.loads(args.core_record.read_text())
        if core.get('kind') == 'fastloop-diagnostic-incremental-core':
            # An incremental core rebuilt from a fastloop plan (frostline-canon3: libsystem_kernel + darlingserver).
            # Its receipt sits next to the record, names this directory as owner, and is pinned by digest.
            diagnostic = args.core_record.parent / 'fastloop-build-receipt.json'
            receipt_core = json.loads(diagnostic.read_text())
            assert receipt_core.get('kind') == 'fastloop-diagnostic-incremental-core'
            assert receipt_core.get('passed') is True
            assert receipt_core.get('owner') == str(args.core_record.parent)
            assert core.get('diagnostic_receipt') == sha(diagnostic)
        else:
            assert core['kind'] == 'arm-workqueue-core-build' and core['passed'] is True
        assert core['inputs'] == json.loads((INFRA / 'arm-workqueue/inputs.json').read_text())
        build = core['build']
        for a in build['artifacts'].values():
            assert sha(a['path']) == a['sha256']
        record['core_record'] = {'path': str(args.core_record), 'sha256': args.core_sha256}
        preparation_stage('core-authenticated')
        app_dir = args.app_directory.resolve(strict=True)
        receipt, xct = app_launch_receipt(app_dir, args.app_receipt_sha256, getattr(args, 'xct', None), record)
        app = app_dir / 'expanded' / receipt['app_name']
        record['app_before'] = verify_app(app, receipt)
        record['app_input'] = {'receipt_sha256': args.app_receipt_sha256, 'kind': receipt['kind'], 'path': str(app),
                               'bundle_id': receipt['bundle_id'], 'native_source_correspondence': 'unestablished',
                               'native_build_host': 'supplied existing Mac-built ARM64 simulator product'}
        preparation_stage('app-authenticated')
        h = load('frozen_hello', LAB / 'arm-hello/tool/015d75f57f53/runtime/arm-hello/hello.py')
        native = h.native_root(h.LOCK['compiler']['root'], need=args.prebuilt_store is None)   # the lane's folder; <NATIVE_BUILD> to replay
        # canon4.35.3: darlingserver (and only it: the harness Server's argv) starts with a raised soft RLIMIT_NOFILE
        record['darlingserver_nofile'] = ds_nofile = darlingserver_nofile(fl_switch('DARLINGSERVER_NOFILE', ''))
        record['darlingserver_task_fd_cap'] = darlingserver_task_fd_cap(fl_switch('DARLINGSERVER_TASK_FD_CAP', ''), ds_nofile['soft'])
        harness_ready(h, run, LIMITS, ds_nofile['soft'])
        if os.environ.get('FROSTLINE_RUNTIME_TRANSFER'):   # canon4.10 P99: installed box: the closure receipt + manifest (metadata)
            # frostline derive's copy (STATE/derived/runtime-transfer): the manifest uncompressed, so the import-only kit can ship it
            # tokenised; it is checked by the receipt's own sha256 of it, as hello's reader checks the xz's contents
            h.LOCK['runtime']['transfer'] = os.environ['FROSTLINE_RUNTIME_TRANSFER']
            h.load_manifest = transfer_manifest
        u = load('ui_runtime_reader', INFRA / 'ui-frame-probe/run.py')
        if _VERDICTS is not None:   # lab 4 L4-0047: the reader's pinned-image hashes and its independent tree verifier
            u.sha = sha
            runtime_command = command

            def command(name, argv, _inner=runtime_command):
                if name != 'runtime-before' or not _VERDICTS.enabled:
                    return _inner(name, argv)
                out = Path(argv[argv.index('--out') + 1])
                directory = args.runtime_composition.resolve(strict=True)
                binding = [args.runtime_receipt, sha(INFRA / 'ui-runtime-inputs/inputs.py'), str(directory)]
                if runtime_walk is not None and (kept := _VERDICTS.tree_kept('runtime-before', binding)):
                    out.write_bytes(kept[0])
                    record['steps'].append({'name': name, 'verdict': 'kept'})
                    runtime_owed.update(step=record['steps'][-1], identity=kept[1], verify=lambda: verify(name, argv, binding))
                    save()
                    return
                payload, before = _VERDICTS.tree_lookup('runtime-before', binding, directory, runtime_walk and runtime_walk.result())
                integrity['runtime_tree'] = before[0]   # lab 4 L4-0052: part of the resource view generation key
                if payload is not None:
                    out.write_bytes(payload)
                    record['steps'].append({'name': name, 'verdict': 'hit', 'tree_entries': before[1], 'tree_identity': before[0]})
                    save()
                    return
                verify(name, argv, binding, before)

            def verify(name, argv, binding, before=None, _inner=runtime_command):
                out, directory = Path(argv[argv.index('--out') + 1]), args.runtime_composition.resolve(strict=True)
                before = before or _VERDICTS.tree_identity(directory)
                out.unlink(missing_ok=True)
                _inner(name, argv)
                verified = json.loads(out.read_text())
                if verified.get('pass') is True and verified.get('receipt_sha256') == args.runtime_receipt:
                    record['steps'][-1]['verdict_recorded'] = _VERDICTS.tree_record('runtime-before', binding, directory, before, out.read_bytes())
                return verified
        runtime_owed = {}
        if own_row is None:
            runtime = u.selected_runtime(args, h, run, command)
        else:
            runtime = sealed_runtime(args)
            integrity['runtime_tree'] = 'sealed:' + runtime['manifest_sha256']
        if _VERDICTS is not None:
            command = runtime_command
        record['runtime'] = {'receipt_sha256': runtime['receipt_sha256'], 'runtime_root': runtime['runtime_root']}
        if overlay_version := os.environ.get('FROSTLINE_OVERLAY_VERSION'):
            record['frostline_overlay_version'] = overlay_version
        if device_profile and (refusal := profiles.runtime_refusal(device_profile, runtime['runtime_root'])):
            raise RuntimeError(refusal)
        preparation_stage('runtime-selected')
        dns_namespace = dns_process = None
        if args.dns_sd_build is not None:
            # Same admission as the Foundation acceptance worker: a fresh,
            # empty, owned short namespace whose daemon was built for it and
            # never started. The app prefix is created inside it so the app's
            # /var/run/mDNSResponder is the daemon's actual Unix socket.
            assert sha(args.dns_sd_build) == args.dns_sd_sha256 and sha(args.dns_sd_serve) == args.dns_sd_serve_sha256
            mdns = json.loads(args.dns_sd_build.read_text())
            assert mdns.get('passed') is True and mdns.get('status') == 'Linux-built-not-executed' and mdns.get('daemon_started') is False
            mdns_prefix = Path(mdns['prefix'])
            assert (mdns_prefix.parent.parent == workspace.output_root() and re.fullmatch(r'dn-[0-9a-f]{8}', mdns_prefix.parent.name)
                    and mdns_prefix.name == 'p' and mdns_prefix.resolve() == mdns_prefix and mdns_prefix.stat().st_uid == os.getuid()
                    and not any(mdns_prefix.iterdir())), 'DNS-SD prefix is not the fresh empty owned short namespace'
            assert mdns['physical_uds'] == str(mdns_prefix / 'var/run/mDNSResponder') and len(os.fsencode(mdns['physical_uds'])) <= 107
            assert sha(mdns['binary']['path']) == mdns['binary']['sha256']
            dns_namespace = mdns_prefix.parent
            record['dns_sd'] = {'build': {'path': str(args.dns_sd_build), 'sha256': args.dns_sd_sha256, 'binary': mdns['binary'],
                                          'prefix': str(mdns_prefix)},
                                'serve': {'path': str(args.dns_sd_serve), 'sha256': args.dns_sd_serve_sha256},
                                'host_DNS_changed': False, 'network_qualified': False}
        # no program into the prefix: the app is started where it was staged, and a copy of it would lie in memory for the device's whole life
        prefix, files = h.make_prefix(str(dns_namespace if dns_namespace else run), build, None)
        prefix_id = prefix_identity(prefix)   # SEC-H2: a relaunch checks the prefix is still this directory (_generations)
        if dns_namespace is not None:
            assert Path(prefix) == dns_namespace / 'p', 'app and DNS-SD prefixes differ'
        # the native recorder's takes (DisplayHost writes them from inside the guest's domain): beside p, in the write root
        (Path(dns_namespace or run) / 'native').mkdir(mode=0o770)
        if dns_namespace is not None:
            dns_process = dns_sd_start(args, run, record, *dns_output_check(workspace.output_root(), run.name))   # launch.py made the folder
        preparation_stage('prefix-created')
        if args.runtime_additions is not None:
            additions = load('runtime_additions', SRC / 'ui-runtime-inputs/additions.py')
            record['runtime_additions_source_sha256'] = sha(SRC / 'ui-runtime-inputs/additions.py')
            record['runtime_additions'] = additions.install(args.runtime_additions, args.runtime_additions_receipt, prefix, files, store=_VERDICTS)
        preparation_stage('additions-installed')
        app_copy = Path(prefix) / 'Applications' / receipt['app_name']
        if args.software_display:
            # Launch the authenticated input through mldr's normal SystemRoot
            # path conversion. No copy, unbound overlay, or escaped symlink is
            # treated as another app. The child is denied writes below.
            app_copy = app
            record['app_input_view'] = {'path': str(app), 'source': str(app),
                                      'receipt_sha256': args.app_receipt_sha256,
                                      'mode': 'Direct authenticated SystemRoot input; Landlock denies historical-input writes.'}
        else:
            shutil.copytree(app, app_copy, symlinks=True)
        # lab 4 L4-0047: the direct software-display input is the same path verify_app checked above
        record['app_copy_before'] = dict(record['app_before'], same_input_as='app_before') if app_copy == app else verify_app(app_copy, receipt, guest_root(prefix))
        test_copy = None
        if xct and xct['mode'] == 'hosted':
            test_copy = copy_hosted_test_bundle(app, Path(prefix), xct, record)
        (Path(prefix) / 'frames').mkdir()
        # lab 3 v56 L3-0309: a Darwin root has /dev; the prefix had none, so every open("/dev/urandom") (libsodium's only
        # random source, sodium_init -> sodium_misuse -> abort: Ente Auth), /dev/null and /dev/zero failed with ENOENT
        # (MEASURED v56 randprobe). Host-escape links to the host's character devices: fstat reports S_IFCHR, reads work.
        # Only these four; no other host device is reachable through the prefix.
        pdev = Path(prefix) / 'dev'
        pdev.mkdir(mode=0o755, exist_ok=True)
        for n in ('null', 'zero', 'random', 'urandom'):
            if not os.path.lexists(pdev / n):
                os.symlink('/Volumes/SystemRoot/dev/' + n, pdev / n)
        record['prefix_dev'] = {'links': ['null', 'zero', 'random', 'urandom'], 'target': '/Volumes/SystemRoot/dev/<name>'}
        # lab 3 v62 L3-0344: a Darwin root has /tmp (-> private/tmp, mode 1777); the prefix had neither, so writing /tmp/x failed
        # with ENOENT (MEASURED v62 gaps62: open and -[NSString writeToFile:] on /tmp; the build stream's CardDecks, 3 tests). A
        # simulator process writes the Mac's /tmp. Here each device gets its own: <prefix>/private/tmp, empty at launch, gone
        # with the device. Kill switch: FROSTLINE_PREFIX_TMP=0 (FROSTLINE_CHILD_ENV_FROSTLINE_PREFIX_TMP=0 on the installed route).
        if fl_switch('FROSTLINE_PREFIX_TMP') != '0':
            ptmp = Path(prefix) / 'private/tmp'
            ptmp.mkdir(parents=True, exist_ok=True)
            os.chmod(ptmp, 0o1777)
            if not os.path.lexists(Path(prefix) / 'tmp'):
                os.symlink('private/tmp', Path(prefix) / 'tmp')
            # Device fallback stays outside the application home: an app may clear its TMPDIR while
            # device jobs are starting. confstr then checks /var/tmp, independently of /tmp.
            fallback_tmp = Path(prefix) / 'var/tmp'
            fallback_tmp.mkdir(parents=True, exist_ok=True)
            os.chmod(fallback_tmp, 0o1777)
            record['prefix_tmp'] = {'path': '/private/tmp', 'link': '/tmp -> private/tmp', 'mode': '1777',
                                    'fallback': '/var/tmp', 'scope': 'device'}
        if args.darlingserver_zerocopy:   # lab 2 C36: read once by darlingserver at start
            (Path(prefix) / 'private/var/run').mkdir(parents=True, exist_ok=True)
            (Path(prefix) / 'private/var/run/frostline-dserver-zerocopy').write_text('1\n')
            record['darlingserver_zerocopy'] = {'request': 'private/var/run/frostline-dserver-zerocopy'}
        groot = guest_root(prefix)   # SEC-H2: the seed writes go by folder fd below the guest write root, as later writes do
        guest_mkdir(groot, Path(prefix) / 'shared-resources')
        guest_mkdir(groot, Path(prefix) / 'Users/runner', parents=True)
        # lab 2 C116: SIMULATOR_SHARED_RESOURCES_DIRECTORY names the device data home, as on a Mac, where it is the device's data
        # directory: the daemons' HOME and containermanagerd's Containers root. Frostline's device home is /Users/runner (the HOME of
        # every process, Containers/ included) and the variable named a separate /shared-resources, so FileProvider (its simulator
        # home is that variable: +[NSURL fp_homeDirectoryPathForUserID:], V 23F77) found no container root above a picked file and
        # every bookmark extension failed with "No valid file provider found from URL" (MEASURED lab 2 t52 p7; p8 with the variable
        # = /Users/runner in the picker only: the pick returned). The runtime-keyed LaunchServices store stays outside the app data:
        # /Users/runner/var is a link to /shared-resources/var (the app-data save keeps links as links). FROSTLINE_SSRD_HOME=0 = off.
        # lab 2 t120: AutomationMode's state folder. automationmode-writer keeps Automation Mode's state in the file
        # $SIMULATOR_SHARED_RESOURCES_DIRECTORY/var/db/com.apple.dt.automationmode/automation-enabled and does not create the folder
        # (a Mac simulator's data directory has it). Without it testmanagerd's request to enable Automation Mode failed (mktemp,
        # MEASURED t120 p9), XAMIsAutomationModeEnabled() stayed false, and every app's XCTAutomationSession rejected XCUITest's
        # connection: no automation session, so XCTest evaluated every query locally (no remote queries; SpringBoard's interrupting
        # alert lost its application). FROSTLINE_AUTOMATIONMODE_DIR=0 = off.
        ssrd_home = fl_switch('FROSTLINE_SSRD_HOME') != '0'
        seed_home_folders(groot, prefix, receipt['bundle_id'], ssrd_home, fl_switch('FROSTLINE_AUTOMATIONMODE_DIR') != '0')
        if ssrd_home:
            record['ssrd_home'] = {'SIMULATOR_SHARED_RESOURCES_DIRECTORY': '/Users/runner', 'var': '/shared-resources/var'}
        if args.host_system_cf:  # lab 3 0180
            cf_link = Path(prefix) / 'System/Library/Frameworks/CoreFoundation.framework'
            cf_link.parent.mkdir(parents=True)
            # lab 3 v191: the target goes through the host path, as SIMULATOR_ROOT does. The view's links are relative to its host
            # location and climb out of the prefix, so they resolve from /Volumes/SystemRoot/<prefix>/runtime-resources but not from
            # the prefix root. 26.5 views hold a real CoreFoundation.framework directory, so either path worked there; a 27.2 view
            # links all of System/Library/Frameworks, and CFBundleCreate on /runtime-resources/... returned NULL, which crashed every
            # bundle localization lookup (lsd, Pocket Casts: CFBundleGetInfoDictionary(NULL) in __copyAppleLocalizations).
            cf_target = '/Volumes/SystemRoot' + str(Path(prefix).resolve() / 'runtime-resources/System/Library/Frameworks/CoreFoundation.framework')
            os.symlink(cf_target, cf_link)
            record['host_system_cf'] = {'link': '/System/Library/Frameworks/CoreFoundation.framework', 'target': cf_target,
                'reason': 'CF _copyAppleLocalizations opens the host CoreFoundation bundle path (Mac simulator: the host bundle)',
                'files_added': 0}
        if args.trust_roots:   # lab 4 L4-0123: the device user trust store (simctl keychain add-root-cert), user data
            record['trust_roots'] = seed_trust_store(groot, Path(prefix) / 'Users/runner', args.trust_roots,
                                                     config.entrypoint.parents[1] / 'tools/trust_roots.py')
        import plistlib
        dictation_sha = seed_home_preferences(groot, Path(prefix) / 'Users/runner', args, record)
        if args.view_services:
            # lab 2 C69: the same value as a managed preference of the device user. A view service moves HOME into a data
            # container (SafariViewService: MobileSafari's) and CF's direct mode then reads user domains from that container,
            # where the seed is not; managed preferences are read whatever the process's HOME. MEASURED t25: without it
            # SafariViewService posted availability-changed 398 times per keyboard bring-up (main thread 100% CPU, later touches
            # and keys never dispatched); with it, 2 (ic25). The any-user domain (/Library/Preferences) is not read (ic15).
            managed = Path(prefix) / 'Library/Managed Preferences/mobile/com.apple.assistant.support.plist'
            guest_write(groot, managed, plistlib.dumps(DICTATION_SEED, fmt=plistlib.FMT_BINARY), parents=True)
            record['dictation_status_managed_seed'] = {'path': str(managed), 'value': DICTATION_SEED}
        # lab 5 r11: the device time zone. A simulator process reads the Mac's /etc/localtime (a link into
        # /var/db/timezone/zoneinfo, itself a link to /usr/share/zoneinfo) and the zone files there (MEASURED: the app's
        # readlink /etc/localtime, open /usr/share/zoneinfo/<zone> and posixrules all failed ENOENT in the device, so the status
        # bar clock, CoreFoundation and the C library were on UTC whatever the host's zone). The host's zone database is copied
        # (compiled TZif files, about 4 MB, not Apple's) and /etc/localtime names the zone. Absent: nothing is written.
        if args.device_timezone:
            _tz_t0 = time.monotonic()
            _tz_src = Path('/usr/share/zoneinfo')
            assert re.fullmatch(r'[A-Za-z0-9_-]{1,32}(/[A-Za-z0-9_-]{1,32}){0,2}', args.device_timezone), 'device time zone name'
            if not (_tz_src / args.device_timezone).is_file():
                raise SystemExit('--device-timezone: this host has no zone %s in %s' % (args.device_timezone, _tz_src))
            _tz_dst = Path(prefix) / 'usr/share/zoneinfo'
            if not _tz_dst.exists():
                _tz_dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(_tz_src, _tz_dst, symlinks=False, ignore_dangling_symlinks=True,
                                ignore=shutil.ignore_patterns('posix', 'right', '*.tab', '*.zi', '*.list'))
            _tz_db = Path(prefix) / 'var/db/timezone'
            _tz_db.mkdir(parents=True, exist_ok=True)
            _tz_etc = Path(prefix) / 'etc'
            _tz_etc.mkdir(parents=True, exist_ok=True)
            for _tz_link, _tz_to in ((_tz_db / 'zoneinfo', '/usr/share/zoneinfo'),
                                     (_tz_etc / 'localtime', '/var/db/timezone/zoneinfo/' + args.device_timezone)):
                if _tz_link.is_symlink() or _tz_link.exists():
                    _tz_link.unlink()
                _tz_link.symlink_to(_tz_to)
            record['device_timezone'] = {'zone': args.device_timezone, 'localtime': '/etc/localtime -> ' + os.readlink(_tz_etc / 'localtime'),
                                         'database': str(_tz_dst), 'ms': round((time.monotonic() - _tz_t0) * 1000, 1)}
        # lab 2 C88 (TRIAGE #30/#34): every key here is injected as a down with its up right behind it, never a hold. UIKit
        # still opens the hardware-keyboard press-and-hold accent popover when the key's repeat timer fires before the key-up
        # is handled (a busy main thread: SafariViewService's sign-in sheet, SwiftUI/script-driven apps), and the popover then
        # eats the next key (Return included). In 23F77 -[UIApplication _handleKeyboardPressEvent:] arms that repeat timer only
        # when _AXSKeyRepeatEnabled() (com.apple.Accessibility KeyRepeatEnabled, default YES) answers YES, and
        # -[_UIKeyboardStateManager handleKeyEvent:executionContext:] presents the popover only for a repeat key-down
        # (_isARepeat). With key repeat off no repeat event exists, so no popover in any process, exactly what a quick key
        # press does on the Mac simulator. Written as the device user's preference and as its managed preference: a view
        # service reads user domains from its data container (C69), managed ones whatever its HOME.
        # FROSTLINE_KEY_REPEAT=1 keeps UIKit's default (repeat and press-and-hold on).
        ax_ui = accessibility_seed(args, {'FROSTLINE_UITEST_AX_SEED': fl_switch('FROSTLINE_UITEST_AX_SEED')})   # fix-ax-usable: fl_switch, so launch.py forwards a caller's veto (os.environ never had it on the installed route)
        # lab 2 C188: device settings (frostline up --reduce-motion etc.; simctl spawn ... defaults write on a Mac), each one
        # preference key of the device: written with the seeds here to the device user's and the managed preference file and
        # left there, so later launches keep it until set again.
        dev_seed, device_settings_now, prefs_refused = {}, {}, []
        for ds in getattr(args, 'device_setting', None) or []:
            name, _, val = ds.partition('=')
            if name not in DEVICE_SETTINGS or val not in ('on', 'off'):
                raise SystemExit('run.py: unknown --device-setting %r' % ds)
            domain, key = DEVICE_SETTINGS[name]
            dev_seed.setdefault(domain, {})[key] = val == 'on'
        rm_seed = dev_seed.pop('com.apple.Accessibility', {})
        if os.environ.get('FROSTLINE_KEY_REPEAT', '0') != '1' or ax_ui or rm_seed:
            ax_seed = dict({'KeyRepeatEnabled': False} if os.environ.get('FROSTLINE_KEY_REPEAT', '0') != '1' else {}, **ax_ui, **rm_seed)
            ax_paths, ax_user = seed_device_preferences(prefix, 'com.apple.Accessibility', ax_seed, getattr(args, 'app_data_store', None),
                                                        refused=prefs_refused,
                                                        user_only=[k for k, v in ax_ui.items() if v is False])   # REV-2231: a managed OFF beat the AX start's ON
            record['key_repeat_seed'] = {'paths': [str(p) for p in ax_paths], 'value': ax_seed}
            device_settings_now.update({n: ax_user.get(k) for n, (d, k) in DEVICE_SETTINGS.items() if d == 'com.apple.Accessibility'})
        # every other settings domain, asked or not: the device user's file starts from the saved copy at each launch (a fresh
        # seed such as the keyboard intro above would otherwise win over the saved values, MEASURED: autocorrect off was lost)
        for domain in sorted({d for d, _ in DEVICE_SETTINGS.values()} - {'com.apple.Accessibility'}):
            _paths, user_now = seed_device_preferences(prefix, domain, dev_seed.get(domain, {}), getattr(args, 'app_data_store', None),
                                                       refused=prefs_refused)
            device_settings_now.update({n: user_now.get(k) for n, (d, k) in DEVICE_SETTINGS.items() if d == domain})
        record['device_settings'] = {'asked': list(getattr(args, 'device_setting', None) or []), 'device_user_now': device_settings_now}
        if prefs_refused:
            record.setdefault('saved_preferences_refused', []).extend(prefs_refused)
        record['dictation_status_seed'] = {'path': str(Path(prefix) / 'Users/runner' / DICTATION_PLIST), 'sha256': dictation_sha,
                                          'value': DICTATION_SEED}
        preparation_stage('app-view-ready')
        base_layer = None
        if args.runtime_base_layer is not None:
            base_layer_module = load('runtime_base_layer', SRC / 'ui-runtime-inputs/base_layer.py')
            record['runtime_base_layer_source_sha256'] = sha(SRC / 'ui-runtime-inputs/base_layer.py')
            if args.runtime_base_layer_cache is not None:   # canon4.8 P80
                base_layer_cache = early_layer_cache or load('runtime_base_layer_cache', SRC / 'ui-runtime-inputs/base_layer_cache.py')
                record['runtime_base_layer_cache_source_sha256'] = sha(SRC / 'ui-runtime-inputs/base_layer_cache.py')
                if _VERDICTS is not None and _VERDICTS.enabled:   # lab 4 L4-0048
                    base_layer, base_layer_cache_info = base_layer_cache.custody_verify(
                        base_layer_module, SRC / 'ui-runtime-inputs/base_layer.py', args.runtime_base_layer,
                        args.runtime_base_layer_receipt, args.runtime_base_layer_cache, args.verdict_cache, guest_roots,
                        revoke=revoke, read_only=overlay_mode)
                else:
                    base_layer, base_layer_cache_info = base_layer_cache.verify(
                        base_layer_module, SRC / 'ui-runtime-inputs/base_layer.py', args.runtime_base_layer,
                        args.runtime_base_layer_receipt, args.runtime_base_layer_cache, read_only=overlay_mode)
                record['runtime_base_layer_cache'] = base_layer_cache_info
            else:
                base_layer = base_layer_module.verify(args.runtime_base_layer, args.runtime_base_layer_receipt)
            record['runtime_base_layer'] = {k: v for k, v in base_layer.items() if k != 'entries'}
        own_cache = runtime_cache = None
        if own_row is not None:   # its libraries are in no file: a launch without this cache stops here, with the reason
            own_cache = load('runtime_own_cache', SRC / 'ui-runtime-inputs/own_cache.py')
            record['own_cache_source_sha256'] = sha(SRC / 'ui-runtime-inputs/own_cache.py')
            runtime_cache = own_cache.admit(base_layer['root'], own_row)
        runtime_settle(runtime_owed, runtime_walk, runtime, integrity)
        preparation_stage('base-authenticated')
        if args.font_input is not None:
            resource_view = load('resource_view', SRC / 'ui-runtime-inputs/resource_view.py')
            # lab 2 C115: framework bundle-module directories are real view directories; FROSTLINE_VIEW_MODULE_DIRS=0 (either form) = off
            module_dirs_off = os.environ.get('FROSTLINE_VIEW_MODULE_DIRS', dict(kv.split('=', 1) for kv in (args.child_env or []) if '=' in kv)
                                             .get('FROSTLINE_CHILD_ENV_FROSTLINE_VIEW_MODULE_DIRS', '1')) == '0'
            resource_view.MODULE_DIRS_ON = not module_dirs_off
            asset_data_off = os.environ.get('FROSTLINE_VIEW_ASSET_DATA', dict(kv.split('=', 1) for kv in (args.child_env or []) if '=' in kv)
                                            .get('FROSTLINE_CHILD_ENV_FROSTLINE_VIEW_ASSET_DATA', '1')) == '0'
            resource_view.ASSET_DATA_ON = not asset_data_off   # lab 2 C171
            # lab 2 C181: composed links to merged bundles (the cryptex frameworks) are in-view links; FROSTLINE_VIEW_INROOT_LINKS=0 = off
            inroot_links_off = os.environ.get('FROSTLINE_VIEW_INROOT_LINKS', dict(kv.split('=', 1) for kv in (args.child_env or []) if '=' in kv)
                                              .get('FROSTLINE_CHILD_ENV_FROSTLINE_VIEW_INROOT_LINKS', '1')) == '0'
            resource_view.INROOT_LINKS_ON = not inroot_links_off
            if _VERDICTS is not None and _VERDICTS.enabled:   # lab 4 L4-0047: verdict-backed hashes, protected memo
                resource_view.sha = sha
                if not overlay_mode:
                    resource_view.LAYER_EXEC_CACHE = args.verdict_cache / 'layer-exec-identity.json'
            if not overlay_mode and base_layer is not None and args.runtime_base_layer_cache is not None:   # canon4.8 P80
                resource_view._layer_plan = base_layer_cache.cached_plan(
                    resource_view._layer_plan, SRC / 'ui-runtime-inputs/resource_view.py', args.runtime_base_layer_cache,
                    base_layer_cache_info['key'], base_layer_cache_info, resource_view.switched_off())
            record['resource_view_source_sha256'] = sha(SRC / 'ui-runtime-inputs/resource_view.py')
            install_args = dict(directory=args.font_input, digest=args.font_receipt, prefix=prefix, runtime_root=runtime['runtime_root'],
                glyph_directory=args.glyph_input, glyph_digest=args.glyph_receipt,
                extra_font_directory=args.extra_font_input, extra_font_digest=args.extra_font_receipt,
                icu_directory=args.icu_input, icu_digest=args.icu_receipt,
                icu_shared=False,   # part of the view key (key_args)
                textinputui_directory=args.textinputui_input, textinputui_digest=args.textinputui_receipt,
                runtime_additions=record.get('runtime_additions'), base_layer=base_layer,
                keep_composed_images=sorted(PROVIDER_PINNED_FRAMEWORKS),   # lab 2 C14: DisplayHost maps these by composed path
                **({'ls_bundles': True} if args.view_ls_bundles else {}))   # lab 2 L2-LS-0019 (default key unchanged)
            view_cache = None
            # lab 4 L4-0052: one view per content generation, mounted read-only. Needs the protected verdict store (the
            # composed runtime's verified tree identity), a base layer verify key and a dn-* prefix.
            if _VERDICTS is not None and _VERDICTS.enabled and integrity.get('runtime_tree'):
                view_cache = load('runtime_view_cache', SRC / 'ui-runtime-inputs/view_cache.py')
                if not view_cache.eligible(prefix):
                    view_cache = None
            if view_cache is not None:
                record['view_cache_source_sha256'] = sha(SRC / 'ui-runtime-inputs/view_cache.py')
                key_args = {k: v for k, v in install_args.items() if k not in ('prefix', 'runtime_additions', 'base_layer')}
                key_args.update(dict.fromkeys(resource_view.switched_off(), 'off'))   # a switch changes the view, so it enters the key (default key unchanged)
                # The verified manifest binds the tree without the receipt's provider revision or inode ctimes.
                view_key, key_doc = view_cache.key(SRC / 'ui-runtime-inputs/resource_view.py', key_args, runtime['runtime_root'],
                    'manifest:' + runtime['manifest_sha256'],
                    (locals().get('base_layer_cache_info') or {}).get('key'),
                    (record.get('runtime_additions') or {}).get('receipt_sha256'), prefix, args.verdict_cache.parent)
                view_key, key_doc, views_aside = view_cache.passing(args.verdict_cache.parent, view_key, key_doc)
                # lab 2 C19: the LaunchServices content key of this view: what lsd's scan sees (runtime and additions content, the
                # namespace, the bundle-skeleton rule), not the view's code identity (resource_view.py, flags unrelated to bundles), so a
                # provider or core change keeps the seeded store (MEASURED turn 5: every core or view-source change reseeded, 6-8 min).
                record['ls_content_key'] = hashlib.sha256(json.dumps({'schema': 'lsd-content/1', 'runtime_tree': key_doc.get('runtime_tree'),
                    'runtime_base_layer_receipt': args.runtime_base_layer_receipt, 'additions_receipt': key_doc.get('additions_receipt'),
                    'namespace': key_doc.get('namespace'), 'view_ls_bundles': bool(args.view_ls_bundles),
                    'ls_view_rules': getattr(resource_view, 'LS_VIEW_RULES', None) if args.view_ls_bundles else None},
                    sort_keys=True).encode()).hexdigest()
                try:
                    record['resource_view'], record['view_cache'] = view_cache.install(
                        resource_view, install_args, prefix, args.verdict_cache.parent, view_key, key_doc,
                        _VERDICTS.tree_identity, revoke=revoke,
                        reuse=fl_switch('FROSTLINE_VIEW_REUSE', '1') != '0', read_only=overlay_doc is not None, channel=view_channel,
                        aside=views_aside,
                        long=None if spill_off(args.full_record) else (VIEW_SPILL_KEYS + VIEW_SPILL_LATE_KEYS, VIEW_SPILL_MIN))   # lab 3 v73 (L3-0380): FROSTLINE_CHILD_ENV_FROSTLINE_VIEW_REUSE=0
                except (OSError, subprocess.SubprocessError, AssertionError) as error:
                    record['view_cache'] = {'key': view_key, 'state': 'fallback', 'error': repr(error)}
                    target = Path(prefix) / 'runtime-resources'
                    if view_cache._mountinfo_entry(target) is not None:
                        view_cache.unmount(target, view_channel)
                    if target.is_dir() and not any(target.iterdir()):
                        target.rmdir()
                    view_cache = None
                    if overlay_doc is not None:
                        raise RuntimeError('dev overlay requires an existing mountable resource view: %s' % error) from error
            if view_cache is None:
                if overlay_doc is not None:
                    raise RuntimeError('dev overlay requires resource view reuse')
                record['resource_view'] = resource_view.install(**install_args)
            # lab 2 t174: the per-entry lists wait in a file until resource_view.after() (below); --full-record keeps them in the record
            record['resource_view'] = spill_view_lists(record['resource_view'], run, args.full_record)
            if fl_switch('FROSTLINE_MAC_SIDE_BUNDLES') != '0':
                record['mac_side_bundles'] = link_mac_side_bundles(prefix, MAC_SIDE_BUNDLES if own_row is None else MAC_SIDE_BUNDLES_27)
                if own_row is not None:   # 26.5's libraries are files, and the view's links lead to them
                    record['moved_frameworks'] = link_moved_frameworks(prefix, base_layer['root'])
            preparation_stage('resource-view-installed')
            if args.textinputui_input is not None:
                record['textinputui_source_sha256'] = sha(SRC / 'ui-runtime-inputs/textinputui.py')
        # lab 3 v128: told scale > 1, UIKit recognises the screen (UIScreen _screenType 27 at 1206x2622 px, 402x874 pt) and lays out
        # sheets, popovers and the keyboard dock against its bounding path (-[UIWindow _boundingPath] ->
        # _UIScreenComplexBoundingPathUtilities), a bitmap it loads from UIKitCore.framework/BoundingPathData.bundle/Assets.car
        # (BoundingPathBitmap-1206x2622-402x874-3.00x, idiom universal; MEASURED present and loading in the 23F77 runtime). The device
        # reads it through SIMULATOR_ROOT, the resource view. A view without it (the main lab's lab route builds its view from the
        # trimmed runtime-memory-20261031 root, whose UIKitCore.framework holds only the binary) throws NSInternalInconsistencyException
        # at the first sheet ("Failed to load bounding path bitmap data"). At 1x the screen type is unknown (-1) and UIKit uses a
        # rectangle, so such a device gets 1x, said here and in result.json, instead of an abort.
        if args.screen_scale != 1:
            seen = (record.get('resource_view') or {}).get('view_root') or runtime['runtime_root']
            bounding = Path(seen) / 'System/Library/PrivateFrameworks/UIKitCore.framework/BoundingPathData.bundle/Assets.car'
            if not bounding.is_file():
                record['screen_scale_refused'] = {'asked': args.screen_scale, 'given': 1, 'missing': str(bounding),
                    'why': 'UIKit loads the screen bounding path from this file at scale > 1; without it the first sheet aborts'}
                print('lab 3 v128 run: screen scale %d refused, using 1: the device runtime has no %s (a trimmed runtime root)'
                      % (args.screen_scale, bounding), file=sys.stderr, flush=True)
                args.screen_scale = 1
        env = h.base_env(prefix, runtime, {h.PROFILE_VARIABLE: 'experimental-darwin23', h.EMULATION_VARIABLE: h.EMULATION})
        reset_device_time_env(env)
        env['OS_ACTIVITY_MODE'] = 'disable'  # no os_log stream to anyone; DisplayHost sets it for every job too (spawn_env.h)
        if fl_switch('FROSTLINE_SCENE_CLIENT', '1') == '0': env['FROSTLINE_SCENE_CLIENT'] = '0'   # lab 2 t152: off switch (the launcher marks the UI-test target)
        if device_profile:   # device-sizes step 1: every process of the device reads its screen from here (screen_geometry.h)
            env.update(profiles.env(device_profile))
            record['device_profile'] = {'id': device_profile['id'], 'name': device_profile['name'],
                                        'points': device_profile['screen']['points'], 'path': str(args.device_profile),
                                        'sha256': sha(args.device_profile), 'env': profiles.env(device_profile),
                                        'unmeasured': device_profile.get('unmeasured', [])}   # inferred, not Mac-measured: provisional
        page_path = workspace.output_root() / 'protected' / 'time-pages' / (run.name + '.page')
        if getattr(args, 'start_date', None) is not None:
            args.time_scale_live = True   # another date is a first segment of the time page; the static epochs have one date for both sides
        asked_live = bool(getattr(args, 'time_scale_live', False))
        if getattr(args, 'frame_step_box_off', False) and not getattr(args, 'frame_step_ready', False):
            frame_step_off(record, control, frame_step_core_refusal(core) or FRAME_STEP_BOX_OFF)
        if getattr(args, 'frame_step_auto', False) and not getattr(args, 'frame_step_ready', False):
            # live frame step: the variant's pieces on every device that can have them (frame_step_auto_refusal)
            off = frame_step_auto_refusal(args, core, guard_guest_launch, guest_guard, page_path)
            if off is None:
                args.time_scale_live = args.frame_step_ready = True
                record['frame_step_auto'] = {'on': True}
            else:
                frame_step_off(record, control, off)
        if args.time_scale != 1 or getattr(args, 'time_scale_live', False):
            # lab 3 v61 L3-0331: one epoch for the whole device. libsystem_kernel (every Darwin process; execve keeps it for
            # programs started with a replaced environment) and darlingserver (h.Server inherits this process's environment)
            # read the same three variables: device time = E + (host - E) / N, a relative wait lasts N times longer.
            live = getattr(args, 'time_scale_live', False)
            if not (1 if live else 2) <= args.time_scale <= (64 if live else 1000):
                raise SystemExit('--time-scale wants 2..1000 (1..64 with --time-scale-live)')
            ts_env = {'FROSTLINE_TIME_SCALE': str(args.time_scale),
                      'FROSTLINE_TIME_EPOCH_NS': str(time.clock_gettime_ns(time.CLOCK_MONOTONIC)),
                      'FROSTLINE_TIME_EPOCH_REAL_NS': str(time.clock_gettime_ns(time.CLOCK_REALTIME))}
            if live:   # lab 3 v152 D251: the page every device process maps; the epochs are its first segment
                TimePage.require_guard(guard_guest_launch, guest_guard)
                # The device can write its prefix, run directory and scratch. This sibling is protected by Landlock (page_path).
                if len(os.fsencode(page_path)) > 280:
                    raise RuntimeError('the time-page path exceeds the 280-byte core limit')
                core_supports_live_time = 'live-time-page' in (core.get('capabilities') or ())
                if not core_supports_live_time:
                    # Keep the device usable for live interaction on older cores. Refuse clock control before any hold.
                    (control / 'frostline-time-page.unsupported').touch()
                def make_page():
                    return TimePage(page_path, args.time_scale, int(ts_env['FROSTLINE_TIME_EPOCH_NS']),
                                    int(ts_env['FROSTLINE_TIME_EPOCH_REAL_NS']), core_supports_live_time=core_supports_live_time,
                                    a_real=None if getattr(args, 'start_date', None) is None else args.start_date * 10**9)

                # review of #1136 (P1 1, P2 5): the control page is the runner's, next to the time page (every device process
                # finds it at $FROSTLINE_TIME_PAGE.step); FROSTLINE_GLASS_HINT_GRID=0 is its grid-off flag. Page, control page
                # and warden are set up here, before any guest starts (frame_step_prepare)
                _sizes = ([(402, 874)] if not device_profile else
                          [p['points'] for p in profiles.screens(device_profile)] or [device_profile['screen']['points']])
                _sc = max(1, int(getattr(args, 'screen_scale', 1) or 1))
                page = frame_step_prepare(args, record, control, make_page, fl_switch('FROSTLINE_GLASS_HINT_GRID', '') == '0',
                                          sorted({(int(_sw) * n, int(_sh) * n) for _sw, _sh in _sizes for n in (1, _sc)}), asked_live)
                if page is None:
                    live, ts_env = False, {}
                else:
                    TIME_PAGE['page'] = page
                    ts_env['FROSTLINE_TIME_PAGE'] = str(page.path)
            env.update(ts_env)
            os.environ.update(ts_env)
            if ts_env:
                record['time_scale'] = {'n': args.time_scale, 'epoch_monotonic_ns': int(ts_env['FROSTLINE_TIME_EPOCH_NS']),
                                        'epoch_realtime_ns': int(ts_env['FROSTLINE_TIME_EPOCH_REAL_NS']),
                                        'device_time': 'epoch + (host - epoch) / n (CLOCK_MONOTONIC and CLOCK_REALTIME)'}
            if live:
                record['time_scale'].update(live=True, page=ts_env['FROSTLINE_TIME_PAGE'], segments=TIME_PAGE['page'].segments,
                                            device_time='a + (host - h) / n of the current segment (live, D251)')
        # lab 3 v85 L3-0417 + D218 (canon4.37): in-process psynch (libsystem_kernel) is ON by default in the core. The switch
        # DARLING_PSYNCH_INPROC=0 (runner env, or FROSTLINE_CHILD_ENV_DARLING_PSYNCH_INPROC=0 on the installed route) sends every
        # psynch call back to darlingserver. A device property: every Darwin process of the device reads it at start (execve
        # passes an explicit value on to programs started with a replaced environment). #562 did not carry this runner part.
        # canon4.37 r4: the RUNNER default is OFF. MEASURED 11-16 (main lab, a since-removed orphan probe, orphan-live/): with it on,
        # a device daemon whose threads only wait in-process outlives a dead darlingserver (4 of 13 clients alive 4 s after
        # the server's SIGKILL, 0 of 19 with it off) and its kqueue threads then spin on the dead kqchan socket (libkqueue
        # evfilt_machport_copyout: recv returns 0 at EOF, ~10,000 rounds/s per thread). After a native relaunch nothing reaps
        # them until `down`, and they starve the next generation (NetNewsWire relaunch 15-44 s instead of 6 s, 2 of 7
        # sessions). FROSTLINE_CHILD_ENV_DARLING_PSYNCH_INPROC=1 turns it on for a device (games: Bevy ~21 presents/s against ~13, by Indium's own present rate).
        # Default on again when a process dies with its server (core) and the leftover sweep sees every process (runner).
        psynch_inproc = fl_switch('DARLING_PSYNCH_INPROC', '0')
        if psynch_inproc not in ('0', '1'):
            psynch_inproc = '0'
        env['DARLING_PSYNCH_INPROC'] = psynch_inproc
        os.environ['DARLING_PSYNCH_INPROC'] = psynch_inproc
        record['psynch_inproc'] = psynch_inproc
        # canon4.30: darlingserver's own switches reach it only through this process's environment (h.Server inherits it), and
        # launch.py gives run.py a fixed environment, so D156/D161's documented switch never arrived (MEASURED: ownCloud trapped
        # with DARLINGSERVER_MEMORY_ENTRY_DEFAULT_SHARE=0 set for `frostline up`). Read through fl_switch (runner env or
        # FROSTLINE_CHILD_ENV_<NAME>) and export them before the server starts.
        # canon4.31: D162's export retire switch (DARLING_EXPORT_STALE_RETIRE=0 turns it off) the same way
        # lab 3 v171: D254's cancel re-arm (DARLING_TIMER_CANCEL_REARM) the same way; B10: on by default (DARLINGSERVER_SWITCHES)
        project_darlingserver_switches(fl_switch, os.environ, record)
        if args.daemon_logs and 'app' in args.daemon_logs.split(','):
            # lab 2 C26 (diagnostic): daemon-log tag `app` mirrors the app's own os_log to its stderr (OS_ACTIVITY_DT_MODE)
            del env['OS_ACTIVITY_MODE']
            env['OS_ACTIVITY_DT_MODE'] = 'YES'
        # No cfprefsd runs under Frostline: select CoreFoundation's direct preferences mode
        # (lab 2 root fix of the dictation-availability flood, core-sbx recipe).
        env['__CFPREFERENCES_AVOID_DAEMON'] = '1'
        record['cfprefs_direct_mode_env'] = '__CFPREFERENCES_AVOID_DAEMON=1'
        # launchd-style daemons spawned by DisplayHost (arm-display LINUX_DISPLAY_DAEMONS): program|plist-or-=names|tag
        daemons = []
        if args.trustd_daemon:
            # DisplayHost reserves trustd's plist MachServices, spawns the genuine trustd from the resource view and
            # hands it the receive rights on check-in (routine 805).
            if not args.software_display or args.runtime_additions is None:
                raise RuntimeError('--trustd-daemon needs --software-display and the trustd runtime additions')
            daemons.append('/usr/libexec/trustd|/System/Library/LaunchDaemons/com.apple.trustd.plist|trustd')
            record['trustd_daemon'] = {'program': '/usr/libexec/trustd', 'plist': '/System/Library/LaunchDaemons/com.apple.trustd.plist',
                                       'provisioning': 'runtime additions',
                                       'output': ['frames/trustd.stdout', 'frames/trustd.stderr', 'frames/trustd-status.txt']}
        if args.securityd_daemon:
            # The simulator's keychain: launchd_sim's com.apple.securityd job. DisplayHost reserves exactly these
            # MachServices (the plist's byte scan would also reserve LaunchEvents/activity names nobody services),
            # and the keychain lives in the app home like a device's data/Library/Keychains.
            if not args.software_display or args.runtime_additions is None:
                raise RuntimeError('--securityd-daemon needs --software-display and the securityd runtime additions')
            services = ['com.apple.securityd', 'com.apple.securityd.general', 'com.apple.securityd.sos',
                        'com.apple.securityd.ckks', 'com.apple.securityd.aps', 'com.apple.security.octagon',
                        'com.apple.security.escrow-update', 'com.apple.security.kcsharing']
            daemons.append('/usr/libexec/securityd|=' + ','.join(services) + '|securityd')
            seed_keychain_folder(groot, Path(prefix) / 'Users/runner')
            record['securityd_daemon'] = {'program': '/usr/libexec/securityd', 'services': services,
                                          'keychain_dir': '/Users/runner/Library/Keychains',
                                          'output': ['frames/securityd.stdout', 'frames/securityd.stderr', 'frames/securityd-status.txt']}
        if args.notifyd_daemon:
            # lab 2 wave 1b (P79): launchd_sim's com.apple.notifyd job (the plist's only MachService). libnotify's
            # notify_post/notify_register_* look the service up in every app (survey: 7/7 runs failed the lookup).
            if args.runtime_base_layer is None:
                raise RuntimeError('--notifyd-daemon needs the runtime base layer (notifyd is not in the composed runtime)')
            daemons.append('/usr/sbin/notifyd|=com.apple.system.notification_center|notifyd')
            record['notifyd_daemon'] = {'program': '/usr/sbin/notifyd', 'services': ['com.apple.system.notification_center'],
                                        'provisioning': 'runtime base layer',
                                        'output': ['frames/notifyd.stdout', 'frames/notifyd.stderr', 'frames/notifyd-status.txt']}
        if args.sharingd_daemon:
            # lab 2 share sheet (L2-SS-0004): launchd_sim's com.apple.sharingd job, reserving only the share-sheet services
            # (the plist also lists AirDrop/handoff/pairing names that need radios and accounts).
            if args.runtime_base_layer is None:
                raise RuntimeError('--sharingd-daemon needs the runtime base layer (sharingd is not in the composed runtime)')
            services = ['com.apple.sharing.sharesheet', 'com.apple.sharing.sharesheetrecipients', 'com.apple.sharing.sharesheetuserdefaults',
                        'com.apple.sharingd', 'com.apple.sharingd.nsxpc', 'com.apple.SharingServices']
            daemons.append('/usr/libexec/sharingd|=' + ','.join(services) + '|sharingd')
            record['sharingd_daemon'] = {'program': '/usr/libexec/sharingd', 'services': services, 'provisioning': 'runtime base layer',
                                         'output': ['frames/sharingd.stdout', 'frames/sharingd.stderr', 'frames/sharingd-status.txt']}
        # lab 2 C50: location services (the stack's demand-only locationd + nanoregistryd + systemstatusd) only for an app whose
        # Info.plist declares a location usage description: iOS never shows a location prompt or delivers a fix to an app without
        # one. Hosting them for every app cost ~5 s of first UI (MEASURED t13 nnw13kF/sn13kF/ice13kF vs turn 12: sharingd's boot
        # looks up locationd, whose boot starts the other two) for apps that cannot use location.
        loc_jobs = ('com.apple.locationd', 'com.apple.nanoregistryd', 'com.apple.systemstatusd')
        if any(j in args.launchd_demand_job for j in loc_jobs):
            try:
                app_info0 = plistlib.loads((Path(app) / 'Info.plist').read_bytes())
            except Exception:
                app_info0 = {}
            loc_keys = sorted(k for k in app_info0 if k.startswith('NSLocation') and k.endswith('UsageDescription'))
            # canon4.14 P200: a record launch keeps them (their steps get recorded). So does a warm phone (up --standby): it starts with Settings,
            # and the app that claims it later may be one that declares its use; nothing starts them before somebody asks
            hosted = bool(loc_keys) or args.prebuilt_record is not None or bool(args.standby_claim)
            if not hosted:
                # lab 2 C82: wcd's boot waits on nanoregistryd's paired-device registry, so a hosted wcd keeps that one (a demand job)
                keep = {'com.apple.nanoregistryd'} if 'com.apple.wcd' in args.launchd_demand_job else set()
                dropped = [j for j in args.launchd_demand_job if j in loc_jobs and j not in keep]
                args.launchd_demand_job = [j for j in args.launchd_demand_job if j not in dropped]
                args.launchd_job = [j for j in args.launchd_job if j not in dropped]
            record['location_services'] = {'hosted': hosted, 'usage_keys': loc_keys,
                                           'rule': 'hosted only for an app that declares NSLocation*UsageDescription, and on a warm phone'}
        relaunch_tags = jobs_started_again(args.standby_claim, args.trustd_daemon)
        demand_tags = []   # lab 2 C16
        job_sockets = []   # lab 2 C104
        job_users = []   # lab 2 C105: tag=uid for jobs whose plist UserName is not root
        runtime_jobs = {}   # tag: the launch list of a runtime launchd job (idle_end_tags)
        job_labels = ['sharingd=com.apple.sharingd'] if args.sharingd_daemon else []   # lab 2 C16: launchd's XPC_SERVICE_NAME
        if args.sharingd_daemon:
            # lab 2 C73: Frostline reserves the share services for demand activation; the warm profile starts sharingd after the first UI.
            # Starting it at arming also brought up lsd, containermanagerd and pkd during the app launch (+0.5-1.5 s first UI,
            # MEASURED lab 2 t26). The simulator plist uses RunAtLoad and KeepAlive.
            relaunch_tags.append('sharingd')
            if args.launchd_demand_start:
                demand_tags.append('sharingd')
                record['sharingd_daemon']['start'] = 'demand'
        if args.ax_systemwide_server:
            # lab 2 C105: the system-wide AX server as a hosted demand job (the helper is compiled below with the other
            # Frostline dylibs); per-pid AX servers (com.apple.iphone.axserver) are kept by DisplayHost per sender pid.
            # (a host path: '//' + the prefix file, as for a job program outside the runtime view)
            # lab 2 t60 C164: it also serves backboardd's com.apple.backboard.hid.services for testmanagerd's device orientation
            # (XCUIDevice.orientation; ax_systemwide.m). FROSTLINE_UITEST_ORIENTATION=0 = off (the name stays unserved, as before).
            axsw_names = 'com.apple.iphone.axserver-systemwide'
            if fl_switch('FROSTLINE_UITEST_ORIENTATION') != '0':
                axsw_names += ',com.apple.backboard.hid.services'
                env['LINUX_DISPLAY_DEVICE_ORIENTATION'] = '1'
            else:
                env['LINUX_DISPLAY_DEVICE_ORIENTATION'] = '0'
            daemons.append('/%s|=%s|axsystemwide' % (Path(prefix) / 'bin/FrostlineAXSystemWide', axsw_names))
            # lab 2 t119: SpringBoard's accessibility role for XCUITest, the same helper program as its own demand job
            # (FrostlineSpringBoard): DisplayHost's RunningBoard names it com.apple.springboard, and it serves the system alert
            # DisplayHost draws as SpringBoard's AX tree (interruption monitors, springboard queries). The system-wide helper
            # starts it with an empty message. FROSTLINE_UITEST_SB_ALERT=0 = off.
            env['LINUX_DISPLAY_SB_ALERT_AX'] = '0' if fl_switch('FROSTLINE_UITEST_SB_ALERT') == '0' else '1'
            if env['LINUX_DISPLAY_SB_ALERT_AX'] == '1':
                daemons.append('/%s|=org.frostline.springboard-ax|axspringboard' % (Path(prefix) / 'bin/FrostlineSpringBoard'))
                relaunch_tags.append('axspringboard')
                job_labels.append('axspringboard=org.frostline.springboard-ax')
                if args.launchd_demand_start:
                    demand_tags.append('axspringboard')
            relaunch_tags.append('axsystemwide')
            job_labels.append('axsystemwide=com.apple.accessibility.frostline-systemwide')
            if args.launchd_demand_start:
                demand_tags.append('axsystemwide')
            if os.environ.get('FROSTLINE_PERPID_SERVICES', '1') != '0':
                env['LINUX_DISPLAY_PERPID_SERVICES'] = 'com.apple.iphone.axserver'
            env['LINUX_DISPLAY_AX_APPS'] = '/frames/frostline-ax-apps.txt'
            env['FROSTLINE_AXSW_PID_STATUS'] = '0' if fl_switch('FROSTLINE_AXSW_PID_STATUS') == '0' else '1'   # C121
            env['FROSTLINE_AXSW_HOSTED_IDENTITY'] = '0' if fl_switch('FROSTLINE_AXSW_HOSTED_IDENTITY') == '0' else '1'   # t58 C159
            # lab 2 C106: testmanagerd's synthesized events (Home, touches, keys) through an event-injector IOHID role, and
            # the host Home action they drive. FROSTLINE_IOHID_INJECTOR=0 = off; FROSTLINE_HOST_HOME=0 keeps the scene.
            if fl_switch('FROSTLINE_IOHID_INJECTOR') != '0':   # canon4.28: or FROSTLINE_CHILD_ENV_ (installed route)
                env['LINUX_DISPLAY_IOHID_INJECTOR'] = '1'
                # lab 2 t59 C161: the injector sets DeviceOpenedByEventSystem on each virtual service, as the event system
                # does, so testmanagerd's Recap stops waiting 10 s per synthesized gesture; FROSTLINE_UITEST_HID_OPENED=0 = off
                if fl_switch('FROSTLINE_UITEST_HID_OPENED') == '0':
                    env['LINUX_DISPLAY_IOHID_VS_OPENED'] = '0'
            # lab 2 t59 C162: the view-service UIS endpoint frees the slots of exited jobs (bound: 8 live), so a UI-test run's
            # 9th app launch initializes; FROSTLINE_UIS_PRUNE=0 = the old fixed count
            if fl_switch('FROSTLINE_UIS_PRUNE') == '0':
                env['LINUX_DISPLAY_UIS_PRUNE'] = '0'
            # lab 2 C106 (opt-in, FROSTLINE_UITEST_OPEN=1): testmanagerd's XCUIApplication launch reaches the host's open-application
            # endpoint and is refused at once (one app per device); off by default because testmanagerd's other systemappservices
            # requests then wait 30 s each on that endpoint (MEASURED t48b: +60 s before the launch).
            ut_cenv = dict(kv.split('=', 1) for kv in (args.child_env or []) if '=' in kv)
            ut_job = os.environ.get('FROSTLINE_UITEST_TARGET_JOB', ut_cenv.get('FROSTLINE_CHILD_ENV_FROSTLINE_UITEST_TARGET_JOB', '0')) == '1'
            if os.environ.get('FROSTLINE_UITEST_OPEN', ut_cenv.get('FROSTLINE_CHILD_ENV_FROSTLINE_UITEST_OPEN', '0')) == '1' or ut_job:
                env['LINUX_DISPLAY_OPEN_FOR_UIKIT_JOBS'] = '1'
                # lab 2 t58 C160: that endpoint serves the daemon's UIKit its own application-support context (listener.m),
                # so testmanagerd's +[UIScreen initialize] returns and XCTest screenshots no longer wait out their timeout
                if fl_switch('FROSTLINE_UITEST_DAEMON_UIS') != '0':
                    env['LINUX_DISPLAY_DAEMON_UIS'] = '1'
            # lab 2 C108 (opt-in, FROSTLINE_UITEST_TARGET_JOB=1; implies the open endpoint above): the UI test's app under test
            # (frostline_test.py C101: FROSTLINE_XCT_UI_TARGET_PATH / _BUNDLE_ID in the runner's child env) is a demand job labelled
            # UIKitApplication:<bundle id>, as SpringBoard names applications, so testmanagerd's XCUIApplication launch starts it
            # through FrontBoard's open service (listener.m C59b/c: the job starts and the request completes with its process
            # handle) instead of being refused. Its scene, compositing and touch routing are the next pieces (REPORT t49).
            # the XCT configuration (xct-run.py --xct; frostline_test.py C101 ui_target: host path, bundle id, executable)
            ut_cfg = json.loads(Path(args.xct).read_text()).get('ui_target') or {} if getattr(args, 'xct', None) else {}
            ut_bid, ut_exe = ut_cfg.get('bundle_id', ''), ut_cfg.get('executable', '')
            if ut_job and ut_cfg.get('path', '').startswith('/') and re.fullmatch(r'[A-Za-z0-9._-]+', ut_bid or ''):
                ut_prog = Path(ut_cfg['path']) / ut_exe
                if re.fullmatch(r'[A-Za-z0-9._ -]+', ut_exe) and ut_prog.is_file() and not set(str(ut_prog)) & set(':|,'):
                    daemons.append('/%s|=|uitarget' % ut_prog)
                    demand_tags.append('uitarget')
                    job_labels.append('uitarget=UIKitApplication:%s' % ut_bid)
                    env['LINUX_DISPLAY_VIEW_SERVICES'] = '1'   # listener.m starts UIKitApplication jobs on an open request
                    if fl_switch('FROSTLINE_UITEST_GLASS') == '0':   # lab 2 t122: launcher.c glass token for the app under test
                        env['LINUX_DISPLAY_UITEST_GLASS'] = '0'
                    if fl_switch('FROSTLINE_UITEST_APP_UI') == '1':   # C122: separate UIS/HID role, no top-level scene yet
                        env['LINUX_DISPLAY_UITEST_APP_UI'] = '1'
                    if fl_switch('FROSTLINE_UITEST_APP_SCENE') == '1':   # C123: experimental second top-level scene
                        env['LINUX_DISPLAY_UITEST_APP_UI'] = '1'
                        env['LINUX_DISPLAY_UITEST_APP_SCENE'] = '1'
                        if fl_switch('FROSTLINE_UITEST_SYNTH_EVENTS') != '0':
                            env['LINUX_DISPLAY_UITEST_SYNTH_EVENTS'] = '1'   # C124
                    env['LINUX_DISPLAY_AX_LOADED_ON_CHECKIN'] = '1'   # display.c C108: kAXAccessibilityLoaded at the app's AX check-in
                    env['LINUX_DISPLAY_DAEMON_UIS_PRUNE'] = '0' if fl_switch('FROSTLINE_UITEST_DAEMON_UIS_PRUNE') == '0' else '1'   # lab 2 t61 C168
                    # lab 2 t60 C163 (DIAGNOSTIC, lab only, off by default): one diagnostic dylib in the app under test (launcher.c);
                    # FROSTLINE_UITEST_TARGET_INSERT=/Volumes/SystemRoot/<host path>.dylib (or FROSTLINE_CHILD_ENV_ of it)
                    ut_ins = fl_switch('FROSTLINE_UITEST_TARGET_INSERT', '')
                    if ut_ins:
                        # lab 2 t61 C167: refuse a library that is not there. dyld skips a missing DYLD_INSERT_LIBRARIES entry
                        # silently, so a typo loaded nothing and the run looked like the probe saw nothing (MEASURED t60).
                        # /Volumes/SystemRoot is the host root in every job; launcher.c still checks the form.
                        ut_host = ut_ins[len('/Volumes/SystemRoot'):] if ut_ins.startswith('/Volumes/SystemRoot/') else ''
                        if not ut_host.endswith('.dylib') or not Path(ut_host).is_file():
                            raise RuntimeError('FROSTLINE_UITEST_TARGET_INSERT=%s: not a /Volumes/SystemRoot/<host path>.dylib that '
                                               'exists on this host' % ut_ins)
                        env['LINUX_DISPLAY_UITEST_TARGET_INSERT'] = ut_ins
                    # lab 2 C153: XCUIApplication launchArguments/launchEnvironment (the open request's __Arguments/__Environment)
                    # reach the target job; C154: RunningBoard terminate requests stop it (XCUIApplication.terminate, relaunch).
                    # FROSTLINE_UITEST_LAUNCH_OPTIONS=0 / FROSTLINE_UITEST_TERMINATE=0 = off (the turn-55 behaviour).
                    for sw, var in (('FROSTLINE_UITEST_LAUNCH_OPTIONS', 'LINUX_DISPLAY_UITEST_LAUNCH_OPTIONS'),
                                    ('FROSTLINE_UITEST_TERMINATE', 'LINUX_DISPLAY_UITEST_TERMINATE')):
                        env[var] = '0' if fl_switch(sw) == '0' else '1'
                    record['uitest_target_job'] = {'bundle': ut_bid, 'program': str(ut_prog), 'tag': 'uitarget', 'start': 'demand (open request)',
                                                   'launch_options': env['LINUX_DISPLAY_UITEST_LAUNCH_OPTIONS'] == '1',
                                                   'terminate': env['LINUX_DISPLAY_UITEST_TERMINATE'] == '1',
                                                   'diagnostic_insert': env.get('LINUX_DISPLAY_UITEST_TARGET_INSERT', '')}
            if ut_job and 'uitest_target_job' not in record:
                record['uitest_target_job'] = {'error': 'no usable ui_target in the XCT configuration', 'ui_target': ut_cfg}
            record['ax_systemwide_server'] = {'program': '/bin/FrostlineAXSystemWide', 'services': axsw_names.split(','),
                                              'perpid': env.get('LINUX_DISPLAY_PERPID_SERVICES', ''), 'apps': '/frames/frostline-ax-apps.txt',
                                              'start': 'demand' if args.launchd_demand_start else 'spawn',
                                              'output': ['frames/axsystemwide.stdout', 'frames/axsystemwide.stderr'],
                                              'springboard': '/bin/FrostlineSpringBoard' if env.get('LINUX_DISPLAY_SB_ALERT_AX') == '1' else None}   # lab 2 t119
        for label in args.launchd_job:
            # lab 2 L2-SS-0011: a runtime launchd job from its own plist, as launchd_sim would load it.
            if args.runtime_base_layer is None:
                raise RuntimeError('--launchd-job needs the runtime base layer (the LaunchDaemons plists)')
            assert re.fullmatch(r'[A-Za-z0-9._-]+', label), label
            view = Path(prefix) / 'runtime-resources'
            # lab 2 C101: or the runtime's Developer LaunchDaemons (testmanagerd: /Developer/Library/LaunchDaemons, which
            # launchd_sim loads as well; launchd.plist lists it under that path)
            # (the resource view leaves that directory empty: the plist is read from the sealed base layer)
            jdir = '/System/Library/LaunchDaemons'
            jplist = None
            dev_plist = Path(args.runtime_base_layer) / 'RuntimeRoot/Developer/Library/LaunchDaemons' / ('%s.plist' % label)
            if not (Path(view) / jdir.lstrip('/') / ('%s.plist' % label)).exists() and dev_plist.is_file():
                jdir, jplist = '/Developer/Library/LaunchDaemons', dev_plist
            jplist = jplist or _view_host_path(view, '%s/%s.plist' % (jdir, LAUNCHD_JOB_FILES.get(label, label)))
            job = plistlib.loads(jplist.read_bytes())
            assert job.get('Label') == label, label
            program = job.get('Program') or job['ProgramArguments'][0]
            names = sorted(job.get('MachServices', {}))
            assert names and all(re.fullmatch(r'[A-Za-z0-9._-]+', n) for n in names), names
            host = _view_host_path(view, program)
            spec = program if host == view / program.lstrip('/') else '/' + str(host)
            # lab 2 L2-LS-0002: the job's own further ProgramArguments (containermanagerd's run modes), and the program's
            # basename as the tag (unique per job: com.apple.containermanagerd and .system run different programs).
            extra = list(job.get('ProgramArguments', [])[1:])
            if label == 'com.apple.configd_sim':
                # lab 2 t143: SimulatorSupport mirrors the Mac's configd (com.apple.SystemConfiguration.configd), which does not
                # exist here: it asserted store_host != NULL and configd_sim crash-looped (MEASURED lab 2 t142, exit 86 x5). Blocked
                # (configd -B <bundle id>); --network-state writes the host's keys instead (network_state.c).
                extra += ['-B', 'com.apple.SystemConfiguration.SimulatorSupport']
            assert len(extra) <= 9 and all(a and not set(a) & set(':|') for a in extra), extra
            # lab 2 C82: the tag from the program's basename, lowercased with every other character as '_' (QuickLook's
            # ThumbnailsAgent is com.apple.quicklook.ThumbnailsAgent); every earlier job's basename is unchanged by this
            tag = re.sub(r'[^a-z0-9_]', '_', os.path.basename(program).lower())
            assert re.fullmatch(r'[a-z0-9_]+', tag), tag
            daemons.append('|'.join(['%s' % spec, '=' + ','.join(names), tag] + extra))
            # lab 2 C104: launchd socket activation. A job's Unix `Sockets` (launch_activate_socket; testmanagerd's
            # TESTMANAGERD_SIM_SOCK) are created by DisplayHost on the job's first activation, their path exported in the
            # entry's SecureSocketWithKey variable as launchd does (display.c launchd_socket_fd).
            for sname, sdef in sorted((job.get('Sockets') or {}).items()):
                sdefs = sdef if isinstance(sdef, list) else [sdef]
                if re.fullmatch(r'[A-Za-z0-9._-]{1,60}', sname) and all(isinstance(d, dict) and d.get('SockFamily', 'Unix') == 'Unix' for d in sdefs):
                    skey = next((d.get('SecureSocketWithKey') for d in sdefs if d.get('SecureSocketWithKey')), '')
                    if not re.fullmatch(r'[A-Za-z0-9_]{0,64}', skey):
                        skey = ''
                    job_sockets.append('%s=%s' % (sname, skey))
            # lab 2 C105: launchd runs a job as its plist's UserName; under Darling every process is euid 0, and fileproviderd then
            # denies all IPC ("Running as euid 0"). Such a job sees uid/gid 501 (mobile) through FrostlineJobIdentity.dylib.
            # FROSTLINE_JOB_USERNAME: comma list of tags (default fileproviderd), 'all' (every such job) or '0' (off).
            # The icon service gets its account's name too, or it throws its drawn icons away at every start (job_identity.c, ICON_GROUP).
            ju = os.environ.get('FROSTLINE_JOB_USERNAME', 'fileproviderd,geod,iconservicesagent')
            if job.get('UserName') not in (None, 'root') and ju != '0' and (ju == 'all' or tag in ju.split(',')):
                job_users.append('%s=501%s' % (tag, ':' + job['UserName'] if tag == 'iconservicesagent' else ''))
            relaunch_tags.append(tag)
            job_labels.append('%s=%s' % (tag, label))
            # lab 2 C16: launchd starts a job without RunAtLoad/KeepAlive on the first lookup of one of its MachServices.
            if label in args.launchd_demand_job or (args.launchd_demand_start and not job.get('RunAtLoad') and not job.get('KeepAlive')):
                demand_tags.append(tag)
            runtime_jobs[tag] = job
            record.setdefault('launchd_jobs', {})[label] = {'program': program, 'host_program': str(host), 'services': names,
                'arguments': extra, 'tag': tag, 'plist': '%s/%s.plist' % (jdir, label), 'output': ['frames/%s.stdout' % tag, 'frames/%s.stderr' % tag],
                'start': 'demand' if tag in demand_tags else 'launch'}
        if args.extensionkit_service:
            # lab 2 C17 (lab 4 L4-0025): ExtensionKit discovery (NSExtension, _EXQueryController, QLPreviewController, share
            # sheet targets) looks up com.apple.extensionkitservice; with no peer the lookup fails (124) and ExtensionFoundation
            # aborts on `as! _EXDiscoveryServiceProtocol` (MEASURED fq1: QLPreviewController). launchd_sim starts this framework
            # XPC service per client; here it is one demand job under the service name.
            if args.runtime_base_layer is None:
                raise RuntimeError('--extensionkit-service needs --runtime-base-layer')
            eks_view = Path(prefix) / 'runtime-resources'
            eks_rel = '/System/Library/Frameworks/ExtensionFoundation.framework/XPCServices/extensionkitservice.xpc/extensionkitservice'
            eks_host = _view_host_path(eks_view, eks_rel)   # as --launchd-job programs: escape links resolved to the host file
            eks = str(eks_host)
            assert eks_host.is_file() and ':' not in eks and '|' not in eks, eks
            daemons.append(('%s' % eks_rel if eks_host == eks_view / eks_rel.lstrip('/') else '/' + eks) + '|=com.apple.extensionkitservice|extensionkitservice')
            demand_tags.append('extensionkitservice'); relaunch_tags.append('extensionkitservice')
            job_labels.append('extensionkitservice=com.apple.extensionkitservice')
            env['LINUX_DISPLAY_XPCSERVICE_INSERT'] = '/bin/FrostlineXPCServiceRole.dylib'
            env['LINUX_DISPLAY_XPCSERVICE_TAGS'] = 'extensionkitservice=com.apple.extensionkitservice'
            record['extensionkit_service'] = {'program': 'ExtensionFoundation.framework/XPCServices/extensionkitservice.xpc/extensionkitservice',
                'host_program': eks, 'services': ['com.apple.extensionkitservice'], 'start': 'demand',
                'insert': '/bin/FrostlineXPCServiceRole.dylib (FROSTLINE_XPC_SERVICE)', 'replaces': 'extension-registry STOPGAP',
                'output': ['frames/extensionkitservice.stdout', 'frames/extensionkitservice.stderr']}
        if args.cfprefsd_daemon:
            # lab 4 L4-0005: launchd_sim's com.apple.cfprefsd.xpc.daemon(.system) jobs. Direct mode runs CF's CFPrefsDaemon
            # inside every process; in the WebKit helpers it raced (MEASURED lab 4: 2/20 stage-1 failures in CF prefs code).
            # DisplayHost and the other daemons keep direct mode; the app child (launcher.c LINUX_CHILD_CFPREFS_DAEMON) and
            # everything it spawns use the shared daemon, as on the simulator.
            if args.runtime_base_layer is None:
                raise RuntimeError('--cfprefsd-daemon needs the runtime base layer')
            daemons.append('/usr/sbin/cfprefsd|=com.apple.cfprefsd.daemon,com.apple.cfprefsd.daemon.system|cfprefsd|daemon')
            env['LINUX_CHILD_CFPREFS_DAEMON'] = '1'
            record['cfprefsd_daemon'] = {'program': '/usr/sbin/cfprefsd', 'argv1': 'daemon',
                                         'services': ['com.apple.cfprefsd.daemon', 'com.apple.cfprefsd.daemon.system'],
                                         'provisioning': 'runtime base layer', 'app_child_env': 'no __CFPREFERENCES_AVOID_DAEMON',
                                         'output': ['frames/cfprefsd.stdout', 'frames/cfprefsd.stderr', 'frames/cfprefsd-status.txt']}
        for xrel in args.framework_xpc_service:
            # lab 2 C53: any framework XPC service of the runtime, hosted like C17's extensionkitservice (launchd_sim starts these per
            # client from the service bundle; here one demand job under the bundle's service name). Name and program are the bundle's
            # own CFBundleIdentifier / CFBundleExecutable.
            if args.runtime_base_layer is None:
                raise RuntimeError('--framework-xpc-service needs --runtime-base-layer')
            xrel = '/' + xrel.strip('/')
            assert xrel.endswith('.xpc') and '..' not in xrel.split('/'), xrel
            xview = Path(prefix) / 'runtime-resources'
            try:
                xinfo = plistlib.loads(_view_host_path(xview, xrel + '/Info.plist').read_bytes())
            except AssertionError:   # its word for "the view has no such name": this runtime has no such service, and hosts none
                record.setdefault('framework_xpc_services_absent', []).append(xrel)
                continue
            xname, xexe = xinfo.get('CFBundleIdentifier'), xinfo.get('CFBundleExecutable') or Path(xrel).stem   # C98: SecureControlService has none
            assert xname and xexe and re.fullmatch(r'[A-Za-z0-9._-]+', xname) and re.fullmatch(r'[A-Za-z0-9._-]+', xexe), xrel
            # C98: a System service (one launchd instance, UIKit's SecureControlService) is one demand job as well
            assert (xinfo.get('XPCService') or {}).get('ServiceType', 'Application') in ('Application', 'System'), xrel
            xprog = xrel + '/' + xexe
            xhost = _view_host_path(xview, xprog)
            assert xhost.is_file() and ':' not in str(xhost) and '|' not in str(xhost), xhost
            xtag = framework_service_tag(xexe)
            daemons.append((xprog if xhost == xview / xprog.lstrip('/') else '/' + str(xhost)) + '|=%s|%s' % (xname, xtag))
            demand_tags.append(xtag); relaunch_tags.append(xtag)
            job_labels.append('%s=%s' % (xtag, xname))
            env['LINUX_DISPLAY_XPCSERVICE_INSERT'] = '/bin/FrostlineXPCServiceRole.dylib'
            env['LINUX_DISPLAY_XPCSERVICE_TAGS'] = ','.join(x for x in [env.get('LINUX_DISPLAY_XPCSERVICE_TAGS', ''), '%s=%s' % (xtag, xname)] if x)
            record.setdefault('framework_xpc_services', []).append({'bundle': xrel, 'service': xname, 'program': xprog, 'start': 'demand',
                'insert': '/bin/FrostlineXPCServiceRole.dylib (FROSTLINE_XPC_SERVICE)', 'output': ['frames/%s.stderr' % xtag]})
        if args.view_services:
            # lab 2 C59: SpringBoard registers each application's SBMachServices and launches the application on their first lookup.
            # The view services (SafariViewService for SFSafariViewController / ASWebAuthenticationSession, ...) are applications of
            # the runtime whose SBMachServices are com.apple.uikit.viewservice.<id>; each is a demand job here, its program the bundle's
            # own CFBundleExecutable, its label UIKitApplication:<bundle id> (as SpringBoard names them).
            if args.runtime_base_layer is None:
                raise RuntimeError('--view-services needs --runtime-base-layer')
            vview = Path(prefix) / 'runtime-resources'
            vroot = Path(args.runtime_base_layer) / 'RuntimeRoot/Applications'
            vseen = set()
            for vinfo_path in sorted(vroot.glob('*.app/Info.plist')):
                try:
                    vinfo = plistlib.loads(vinfo_path.read_bytes())
                except Exception:
                    continue
                vnames = [n for n in (vinfo.get('SBMachServices') or []) if isinstance(n, str) and n.startswith('com.apple.uikit.viewservice.')
                          and re.fullmatch(r'[A-Za-z0-9._-]+', n)]
                vexe, vbid = vinfo.get('CFBundleExecutable'), vinfo.get('CFBundleIdentifier')
                if not vnames or not vexe or not vbid or not re.fullmatch(r'[A-Za-z0-9._-]+', vexe):
                    continue
                vprog = '/Applications/%s/%s' % (vinfo_path.parent.name, vexe)
                vhost = _view_host_path(vview, vprog)
                if not vhost.is_file() or set(str(vhost)) & set(':|'):
                    continue
                vtag = 'vs_' + re.sub(r'[^a-z0-9_]', '', vexe.lower())[:40]
                if vtag in vseen:
                    continue
                vseen.add(vtag)
                daemons.append((vprog if vhost == vview / vprog.lstrip('/') else '/' + str(vhost)) + '|=%s|%s' % (','.join(vnames), vtag))
                demand_tags.append(vtag); relaunch_tags.append(vtag)
                job_labels.append('%s=UIKitApplication:%s' % (vtag, vbid))
                record.setdefault('view_services', []).append({'bundle': vbid, 'program': vprog, 'services': vnames, 'tag': vtag})
            env['LINUX_DISPLAY_VIEW_SERVICES'] = '1'   # lab 2 C59b: FrontBoard opens them for their hosts
            for label in args.system_sheet:
                sheet = system_sheet_job(vview, label)
                if sheet is None or sheet['tag'] in vseen:
                    record.setdefault('system_sheets_absent', []).append(label)
                    continue
                vseen.add(sheet['tag'])
                daemons.append('%s|=%s|%s' % (sheet['spec'], ','.join(sheet['services']), sheet['tag']))
                demand_tags.append(sheet['tag']); relaunch_tags.append(sheet['tag'])
                job_labels.append('%s=%s' % (sheet['tag'], sheet['label']))
                env['LINUX_DISPLAY_SHEET_TAGS'] = ','.join(x for x in [env.get('LINUX_DISPLAY_SHEET_TAGS'), sheet['tag']] if x)
                record.setdefault('system_sheets', {})[label] = {k: sheet[k] for k in ('program', 'services', 'tag')}
            # lab 2 C107: touch paths carry the window server's hit-test security analysis (iohid_touch_injector.m), so a view
            # service that requires authentic touches (the document picker) takes them. FROSTLINE_TOUCH_SECURITY_ANALYSIS=0 = none
            # (runner env or FROSTLINE_CHILD_ENV_).
            if fl_switch('FROSTLINE_TOUCH_SECURITY_ANALYSIS') == '0':   # canon4.29: P294's reader (runner env or FROSTLINE_CHILD_ENV_)
                env['LINUX_DISPLAY_TOUCH_SECURITY_ANALYSIS'] = '0'
            # lab 2 C95 (C97: default): RunningBoard extension launch (DisplayHost starts the extension a launch request names:
            # document picker, PHPicker, an app's share/action extensions). FROSTLINE_EXTENSION_LAUNCH=1 = PlugInKit/NSExtension
            # launches (the default), 'all' = also ExtensionKit managed-endpoint launches (QuickLook's UI extension; its host traps,
            # t40), 0 = the error answer as before (runner env or FROSTLINE_CHILD_ENV_).
            # lab 2 C97: default on. The launched extension runs UIKit (libxpc's _UIApplicationMain run loop, xpc_service_role.m)
            # and takes its host's scene: the document picker's browser and app share extensions draw (MEASURED lab 2 t41;
            # CompatProbe default 95 both ways). FROSTLINE_EXTENSION_LAUNCH=0 = the error answer as before.
            ext_mode = os.environ.get('FROSTLINE_EXTENSION_LAUNCH', dict(kv.split('=', 1) for kv in (args.child_env or []) if '=' in kv)
                                      .get('FROSTLINE_CHILD_ENV_FROSTLINE_EXTENSION_LAUNCH', '1'))
            ext_launch = ext_mode in ('1', 'ek', 'all')   # lab 2 C97: 1 = PlugInKit only; ek = also ExtensionKit-hosted (PHPicker)
            env['LINUX_DISPLAY_EXTENSION_LAUNCH'] = ext_mode if ext_launch else '0'
            # lab 2 C112: an extension launch's managed endpoints are launching ones (runningboard_stub.m rb_ext_nonlaunching);
            # FROSTLINE_EXTENSION_ENDPOINT_NONLAUNCHING=1 = the old non-launching answer (runner env or FROSTLINE_CHILD_ENV_).
            if os.environ.get('FROSTLINE_EXTENSION_ENDPOINT_NONLAUNCHING', dict(kv.split('=', 1) for kv in (args.child_env or []) if '=' in kv)
                              .get('FROSTLINE_CHILD_ENV_FROSTLINE_EXTENSION_ENDPOINT_NONLAUNCHING', '0')) == '1':
                env['LINUX_DISPLAY_EXTENSION_ENDPOINT_NONLAUNCHING'] = '1'
            # lab 2 C113: hosted XPC services and extension jobs read extended attributes of event-only descriptors and get APFS's
            # "no sync root" answer (xpc_service_role.m). FROSTLINE_XPC_FS_COMPAT=0 = off (runner env or FROSTLINE_CHILD_ENV_).
            if os.environ.get('FROSTLINE_XPC_FS_COMPAT', dict(kv.split('=', 1) for kv in (args.child_env or []) if '=' in kv)
                              .get('FROSTLINE_CHILD_ENV_FROSTLINE_XPC_FS_COMPAT', '1')) == '0':
                env['LINUX_DISPLAY_XPC_FS_COMPAT'] = '0'
            # lab 2 C97: with extension launch on, the system document picker's extension (UIDocumentPickerViewController,
            # SwiftUI fileImporter) is started 1 s after the app's handshake (FROSTLINE_EXTENSION_PREWARM_DELAY_MS; MEASURED t41:
            # CompatProbe's document picker 4.9-5.0 s -> 3.1 s, first UI 6.5/6.0/5.8 s vs 6.9/6.6/6.7 s without; at 8 s the picker
            # probe came first and ran cold) and parked in its RunningBoard handshake until a launch request claims it
            # (runningboard_stub.m rb_ext_prewarm). FROSTLINE_EXTENSION_PREWARM=<bundle ids, comma separated> replaces the list,
            # 0 = off (runner env or FROSTLINE_CHILD_ENV_). The lean device profile (launch.py) passes 0 (t174, no shared cache: picker
            # +0.8 s at first use; the extension's private memory is 28 MiB with the cache, 197 MiB without).
            ext_prewarm = fl_switch('FROSTLINE_EXTENSION_PREWARM', 'com.apple.DocumentManagerUICore.Service')
            env['LINUX_DISPLAY_EXTENSION_PREWARM'] = ext_prewarm if ext_launch else '0'
            ext_prewarm_ms = os.environ.get('FROSTLINE_EXTENSION_PREWARM_DELAY_MS', dict(kv.split('=', 1) for kv in (args.child_env or []) if '=' in kv)
                                            .get('FROSTLINE_CHILD_ENV_FROSTLINE_EXTENSION_PREWARM_DELAY_MS', '1000'))
            env['LINUX_DISPLAY_EXTENSION_PREWARM_DELAY_MS'] = ext_prewarm_ms if ext_prewarm_ms.isdigit() else '1000'
            # lab 2 C101: the prewarm starts after the app's first UI (+ the delay); FROSTLINE_EXTENSION_PREWARM_AT=handshake = the
            # C97 start (1 s after the app's handshake, during its first screen)
            ext_prewarm_at = os.environ.get('FROSTLINE_EXTENSION_PREWARM_AT', dict(kv.split('=', 1) for kv in (args.child_env or []) if '=' in kv)
                                            .get('FROSTLINE_CHILD_ENV_FROSTLINE_EXTENSION_PREWARM_AT', 'ui'))
            env['LINUX_DISPLAY_EXTENSION_PREWARM_AT'] = 'handshake' if ext_prewarm_at == 'handshake' else 'ui'
            record['extension_launch'] = {'enabled': ext_launch, 'jobs': 'vs_x_<executable> (hosted, XPC-service role library)',
                                          'output': 'frames/vs_x_*.stderr', 'prewarm': env['LINUX_DISPLAY_EXTENSION_PREWARM'],
                                          'prewarm_delay_ms': int(env['LINUX_DISPLAY_EXTENSION_PREWARM_DELAY_MS']),
                                          'prewarm_at': env['LINUX_DISPLAY_EXTENSION_PREWARM_AT']}
        if args.device_identifiers and args.runningboard_stub:
            # lab 2 C61: the device's identifier seed (32 random bytes, kept for the device); DisplayHost serves identifierForVendor.
            # A hosted lsd gives up its identifier names, so the identifiers are the same with and without the services.
            seedf = Path(args.device_identifiers) / 'identifiers-seed'
            if not seedf.is_file():
                Path(args.device_identifiers).mkdir(mode=0o700, parents=True, exist_ok=True)
                tmp = seedf.with_name('.identifiers-seed.%d' % os.getpid()); tmp.write_bytes(os.urandom(32)); os.chmod(tmp, 0o600)
                try:
                    os.link(tmp, seedf)
                except FileExistsError:
                    pass
                tmp.unlink()
            seed = seedf.read_bytes()
            assert len(seed) == 32, 'device identifier seed'
            env['LINUX_DISPLAY_DEVICE_ID_SEED'] = seed.hex()
            did_names = {'com.apple.lsd.advertisingidentifiers', 'com.apple.lsd.system.advertisingidentifiers'}
            for k, e in enumerate(daemons):
                f = e.split('|')
                if len(f) > 1 and f[1].startswith('=') and did_names & set(f[1][1:].split(',')):
                    f[1] = '=' + ','.join(n for n in f[1][1:].split(',') if n not in did_names)
                    daemons[k] = '|'.join(f)
            record['device_identifiers'] = {'seed_file': str(seedf), 'service': sorted(did_names), 'vendor': 'bundle id without its last component'}
        if daemons:
            record['job_name_room'] = job_name_room(daemons, (SRC / 'arm-display/bootstrap_wire.h').read_text())
            env['LINUX_DISPLAY_DAEMONS'] = ':'.join(daemons)
            if job_labels:
                # lab 2 C16: launchd exports each job's Label as XPC_SERVICE_NAME (BaseBoard's -[NSProcessInfo bs_jobLabel]). MEASURED
                # fo2: lsd's FBSOpenApplicationService open asserts "what part about LaunchServices-only did you not understand?"
                # unless bs_jobLabel is com.apple.lsd.
                env['LINUX_DISPLAY_JOB_LABELS'] = ','.join(job_labels)
                record['launchd_job_labels'] = dict(x.split('=', 1) for x in job_labels)
            # lab 2 C50: an app whose Info.plist declares a location usage description gets locationd started at arming (C44
            # prewarm), as on a simulator, where locationd is always running: the app's first CLLocationManager call is
            # synchronous and otherwise waits for locationd's boot (MEASURED t13 lo13k: main thread blocked > 2.5 s).
            # lab 2 t150: only with --location-prewarm (launch.py: app launches by default, test runs with pwloc). Most apps
            # declare a usage key and never ask (FSNotes, RocketChat), and the prewarmed locationd looks up geod, nanoregistryd
            # and systemstatusd at its boot. Without it locationd starts at the first lookup of its names.
            loc_label = 'com.apple.locationd'
            if (getattr(args, 'location_prewarm', False) and loc_label in args.launchd_job
                    and loc_label in record.get('launchd_jobs', {})):
                try:
                    app_info = plistlib.loads((Path(app) / 'Info.plist').read_bytes())
                except Exception:
                    app_info = {}
                location_usage = sorted(k for k in app_info if k.startswith('NSLocation') and k.endswith('UsageDescription'))
                loc_pw = record['launchd_jobs'][loc_label]['tag'] + '@0'
                if location_usage and loc_pw.split('@')[0] + '@' not in (args.launchd_job_prewarm or ''):
                    args.launchd_job_prewarm = ','.join([x for x in [args.launchd_job_prewarm, loc_pw] if x])
                    record['location_prewarm'] = {'keys': location_usage, 'prewarm': loc_pw}
            asker = system_sheet_asker(record.get('system_sheets', {}), record.get('launchd_jobs', {}))
            if asker:
                env['LINUX_DISPLAY_SHEET_ASKERS'] = asker
                record['system_sheet_askers'] = asker
            together = jobs_started_with(own_row is not None, args.sharingd_daemon, record.get('launchd_jobs', {}))
            if together:
                env['LINUX_DISPLAY_JOB_COMPANIONS'] = ','.join([x for x in [env.get('LINUX_DISPLAY_JOB_COMPANIONS')] if x] + together)
                record['jobs_started_with'] = together
            pauses = job_pauses(own_row is not None)
            if pauses:
                env['LINUX_DISPLAY_JOB_PAUSES'] = pauses
                record['job_pauses'] = pauses
            wait_ms = first_extensions_ms(own_row is not None, args.sharingd_daemon)
            if wait_ms:
                env['LINUX_DISPLAY_FIRST_EXTENSIONS_MS'] = str(wait_ms)
                record['first_extensions_ms'] = wait_ms
            if args.launchd_job_prewarm:   # lab 2 C44
                assert re.fullmatch(r'[a-z0-9_]+@(\+?[0-9]{1,6}|ui)(,[a-z0-9_]+@(\+?[0-9]{1,6}|ui))*', args.launchd_job_prewarm), args.launchd_job_prewarm   # lab 2 C73: @ui
                env['LINUX_DISPLAY_JOB_PREWARM'] = args.launchd_job_prewarm
                record['launchd_job_prewarm'] = {'spec': args.launchd_job_prewarm, 'rule': 'tag@0 at arming, tag@+N N ms after the app launch begins, tag@ui after the app\'s first UI (lab 2 C73); via the demand path'}
            if job_users:   # lab 2 C105 (the identity dylib is compiled below)
                env['LINUX_DISPLAY_JOB_USERS'] = ','.join(job_users)
                env['LINUX_DISPLAY_DAEMON_IDENTITY'] = '/bin/FrostlineJobIdentity.dylib'
                record['launchd_job_users'] = {'jobs': job_users, 'dylib': '/bin/FrostlineJobIdentity.dylib',
                                               'rule': 'plist UserName (not root): getuid/geteuid/getgid/getegid answer 501; 501:NAME: '
                                                       'only the account name and the system version file'}
                # lab 2 C111: in the same jobs a local writable mount answers statfs as "apfs", the type the simulator's data volume
                # has on a Mac (fileproviderd refuses a non-APFS home volume, so the picker had no "On My iPhone").
                # FROSTLINE_JOB_VOLUME_APFS=0 = off (runner env or FROSTLINE_CHILD_ENV_).
                vol_apfs = os.environ.get('FROSTLINE_JOB_VOLUME_APFS', dict(kv.split('=', 1) for kv in (args.child_env or []) if '=' in kv)
                                          .get('FROSTLINE_CHILD_ENV_FROSTLINE_JOB_VOLUME_APFS', '1')) != '0'
                if not vol_apfs:
                    env['LINUX_DISPLAY_JOB_VOLUME_APFS'] = '0'
                record['launchd_job_users']['volume_apfs'] = vol_apfs
            if job_sockets and os.environ.get('FROSTLINE_JOB_SOCKETS', '1') != '0':   # lab 2 C104 (FROSTLINE_JOB_SOCKETS=0: off)
                env['LINUX_DISPLAY_JOB_SOCKETS'] = ','.join(job_sockets)
                record['launchd_job_sockets'] = {'sockets': job_sockets, 'path': '/private/tmp/launchd/<name>',
                                                 'rule': 'Unix Sockets of a hosted job: created on its first launch_activate_socket'}
            if args.service_table is not None and fl_switch('FROSTLINE_LAZY_SERVICES') != '0':
                env.update(services_on_demand(args, record, SRC))
            idle_tags = idle_end_tags(runtime_jobs, demand_tags, args.launchd_job_prewarm)
            if idle_tags or 'LINUX_DISPLAY_SERVICE_TABLE' in env:
                env['LINUX_DISPLAY_JOB_IDLE_END'] = str(JOB_IDLE_END_S)
                env['LINUX_DISPLAY_JOB_IDLE_END_TAGS'] = ','.join(idle_tags)
                record['launchd_idle_end'] = {'tags': idle_tags, 'seconds': JOB_IDLE_END_S,
                                              'rule': 'no transaction open for that long: the service ends, its next message starts it; twice as long after each start'}
            if demand_tags:   # lab 2 C16 (demand jobs always relaunch, as launchd's)
                env['LINUX_DISPLAY_JOB_DEMAND_TAGS'] = ','.join(demand_tags)
                record['launchd_demand_start'] = {'tags': demand_tags, 'rule': 'plist without RunAtLoad/KeepAlive: the first message to one of its MachServices starts it'}
            if relaunch_tags:   # lab 2 L2-LS-0018
                env['LINUX_DISPLAY_JOB_RELAUNCH_TAGS'] = ','.join(relaunch_tags)
                record['launchd_job_relaunch'] = {'tags': relaunch_tags, 'crash_relaunch_max': 5, 'throttle_s': 1,
                                                  'demand': 'a clean exit, or a crash of an on-demand job after reset_s, waits for the next message to a job name',
                                                  # lab 2 C74: 5 consecutive crashes (uptime < 30 s) = a crash loop: the names fail
                                                  # (queued callers get errors), answer 124 for 10 s, then demand-start again; 3 loops = off
                                                  'crash_loop': {'crashes': 5, 'reset_s': 30, 'late_crashes': 10, 'cooldown_s': 10, 'loops_max': 3}}
            if args.daemon_logs:
                assert re.fullmatch(r'[a-z0-9_,]+', args.daemon_logs), args.daemon_logs
                env['LINUX_DISPLAY_DAEMON_LOGS'] = args.daemon_logs
                record['daemon_logs'] = {'tags': args.daemon_logs.split(','), 'label': 'diagnostic', 'env': 'OS_ACTIVITY_DT_MODE=YES for those daemons'}
                if args.daemon_debug_logs:   # lab 2 t50
                    assert re.fullmatch(r'[a-z0-9_,]+', args.daemon_debug_logs), args.daemon_debug_logs
                    env['LINUX_DISPLAY_DAEMON_DEBUG_LOGS'] = args.daemon_debug_logs
                    record['daemon_logs']['debug'] = args.daemon_debug_logs.split(',')
        # lab 4 L4-0056: DisplayHost starts its daemons and the app before its own initialization and holds their
        # bootstrap requests until it is ready (launcher.c early children).
        if early_children(args):
            env['LINUX_DISPLAY_EARLY_CHILDREN'] = '1'
            record['early_children'] = {'env': 'LINUX_DISPLAY_EARLY_CHILDREN=1', 'scope': 'stage-two provider with the adopted registry',
                                        'held': 'bootstrap requests from other PIDs until the provider initialized and published the app'}
        if args.diagnosticd_stub:
            if not args.securityd_daemon:
                raise RuntimeError('--diagnosticd-stub needs --securityd-daemon')
            # lab 3 verdict15: DisplayHost owns com.apple.diagnosticd and drains libtrace's one-way stream messages, so
            # daemons keep their diagnosticd pipe instead of re-looking it up for every os_log (~2,000/s -> ~1-2/s).
            env['LINUX_DISPLAY_DIAGNOSTICD_STUB'] = '1'
            record['diagnosticd_stub'] = {'env': 'LINUX_DISPLAY_DIAGNOSTICD_STUB=1', 'service': 'com.apple.diagnosticd',
                                          'behaviour': 'provider-owned receive right; every message received and destroyed'}
        if args.uis_initialization:
            assert PROVIDER_PINNED_FRAMEWORKS >= {'BoardServices', 'UIKitServices', 'BaseBoard', 'FrontBoardServices', 'QuartzCore', 'UIKitCore', 'BackBoardServices'}
            framework_pins = {
                'BoardServices': '2ab610ba99967721484670e56439b251ab81a698c91986dcfb433cbe4a9a6260',
                'UIKitServices': 'a06f3f3e1d34bdfc48c962ff0142a08255b9367042ae9a331e84d19d19a7f24e',
            }
            if args.frontboard_host_scene:
                framework_pins.update({
                    'BaseBoard': 'e4c4e2f5db9db66a2882114ae27fe0cb1dd330ff6eaaab03838a27160c1c35bc',
                    'FrontBoardServices': 'a24a988d18bb8b29db0bf6ddf61e1dfdd8893a91b46bdd13c4e68f3688404152',
                    'QuartzCore': '674b61f7dcdf75c4590b383ebcbf1d75a54d7f8ed726919732d44d37e8b9ec51',
                    'UIKitCore': 'f5177ba651c3b539f77626b97f78473a6ea173a96349959b9e697ed322c03295',
                })
            if args.hid_delivery_transport_refusal:
                framework_pins['BackBoardServices'] = '3e8daebef2f1dc470543210f9c4f60d71849da81afc03bc89abf37a0a891b5ab'
            framework_inputs, checked, host = {}, [], '/Volumes/SystemRoot'   # where a process of the device sees a file of this machine
            if runtime_cache is not None:
                host = ''   # an install name: dyld answers it from the cache
                framework_inputs, framework_pins = cached_frameworks(own_cache, runtime_cache, own_row, framework_pins), {}
            for name, digest in framework_pins.items():
                directory = 'Frameworks' if name == 'QuartzCore' else 'PrivateFrameworks'
                path = Path(runtime['runtime_root']) / 'System/Library' / directory / (name + '.framework') / name
                row = checked_file(path, digest, sha) if path.is_file() else None
                assert row is not None, name + ' differs from the pinned UIS input'
                checked.append(row)
                framework_inputs[name] = {'path': str(path), 'sha256': digest, 'bytes': path.stat().st_size}
            if checked:
                env['LINUX_DISPLAY_CHECKED_FILES'] = ''.join(checked)
            env.update(LINUX_DISPLAY_UIS_INITIALIZATION='1',
                       LINUX_DISPLAY_UIS_BOARD_SERVICES=host + framework_inputs['BoardServices']['path'],
                       LINUX_DISPLAY_UIS_UIKIT_SERVICES=host + framework_inputs['UIKitServices']['path'])
            if args.frontboard_host_scene:
                env['LINUX_DISPLAY_FRONTBOARD_HOST_SCENE'] = '1'
                # lab 3 v75 (L3-0387): the initialization context names the host's legacy scene (defaultSceneToken), as
                # FrontBoard's does, so a window made in an app delegate's initializer is adopted by that scene
                if fl_switch('FROSTLINE_DEFAULT_SCENE_TOKEN', '1') == '0':
                    env['LINUX_DISPLAY_DEFAULT_SCENE_TOKEN'] = '0'
                record['default_scene_token'] = env.get('LINUX_DISPLAY_DEFAULT_SCENE_TOKEN', '1') != '0'
                for name, key in {'BaseBoard': 'BASEBOARD', 'FrontBoardServices': 'FRONTBOARDSERVICES',
                                  'QuartzCore': 'QUARTZCORE', 'UIKitCore': 'UIKITCORE'}.items():
                    env['LINUX_DISPLAY_FB_' + key] = host + framework_inputs[name]['path']
                if args.genuine_ca_server:
                    env['LINUX_DISPLAY_GENUINE_CA'] = '1'
                    if args.screen_scale != 1:   # lab 3 v126: DisplayHost's virtual display is WN x HN (screen_geometry.h)
                        env['LINUX_DISPLAY_SCREEN_SCALE'] = str(args.screen_scale)
                    _sw, _sh = profiles.framebuffer(device_profile) if device_profile else (402, 874)
                    record['screen_scale'] = {'app': args.screen_scale, 'display_px': [_sw * args.screen_scale, _sh * args.screen_scale],
                                              'framebuffer_px': [_sw, _sh], 'env': env.get('LINUX_DISPLAY_SCREEN_SCALE', '(unset = 1)')}
                if args.bks_keyboard_service:
                    env['LINUX_DISPLAY_BKS_KEYBOARD_SERVICE'] = '1'
                    record['keyboard_service'] = {'requested': True, 'service': 'BKKeyboardService',
                        'mach_name': 'com.apple.backboard.hid-services.xpc', 'same_hid_root_required': True,
                        'registration_enabled': False, 'registered_sources': 0, 'callbacks_sent': 0,
                        'actual_input': False, 'ui_passed': False,
                        'snapshot': 'immutable copy of actual owned registry; sync NSNumber observer setter'}
                if args.iohid_transport:
                    env['LINUX_DISPLAY_IOHID_TRANSPORT'] = '1'
                    record['iohid_transport'] = {'requested': True, 'mach_name': 'com.apple.iohideventsystem',
                        'supported': ['open 70000/70100 type 2', 'matching services 70001/70101',
                                      'clear cache 70003', 'conforms 70006/70106',
                                      'copy property 70011/70111', 'copy properties 70012/70112',
                                      'set property 70014/70114', 'queue_create 70015/70115',
                                      'queue_start 70016', 'queue_stop 70017', 'set notification port 70024'],
                        'refused': 'unimplemented routines use generic MIG error; unknown send-only messages are ignored',
                        'publisher': 'arm-iohid-transport/iohid_touch_injector.m input plans', 'events_published': None,
                        'actual_input': False, 'ui_credit': False}
                if args.hid_delivery_transport_refusal:
                    env['LINUX_DISPLAY_HID_DELIVERY_REFUSAL'] = '1'
                    env['LINUX_DISPLAY_HID_BACKBOARDSERVICES'] = host + framework_inputs['BackBoardServices']['path']
                    record['hid_delivery_transport_refusal'] = {'requested': True, 'hid_delivery_implemented': False,
                        'service': 'BKHIDEventDeliveryManager', 'mach_name': 'com.apple.backboard.hid-services.xpc',
                        'domain': 'org.ios-linux-lab.owned-hid-delivery-refusal',
                        'services_enabled': ['BKHIDEventDeliveryManager', 'BKHIDEventDeliveryObserver'],
                        'interfaces_enabled': {'BKHIDEventDeliveryManager': 'arm-hid-delivery/hid_delivery.m',
                                               'BKHIDEventDeliveryObserver': 'arm-hid-delivery/hid_observer.m'},
                        'manager_rule_inspector': 'observation only: one bounded submitRuleChanges snapshot after full audit and live lease, then the unconditional ENOTSUP refusal/close; no rules applied',
                        'root_endpoint': 'one Mach name, one genuine BS root endpoint; Observer endpoint port must equal the Manager port in this task',
                        'implemented_semantic_subset': 'setObservesDeferringResolutions:(NSNumber *) -> immutable NSSet snapshot',
                        'subscription_state': 'per admitted Observer client; BOOL committed after full context/audit/lease validation before and after store read; cleared on close',
                        'snapshot_source': 'provider actual Manager-owned policy-observation store; initialized empty at Manager creation; no rule apply path',
                        'snapshot_model_scope': 'pending-only Manager registrations with no applied routing state; nonempty/unqualified observation store refused',
                        'unsupported_operations': 'all Manager queries, every non-deferring-only or unsupported submitRuleChanges: shape, and Observer setObservesDeferringChainIdentities: retain explicit refusal/close',
                        'manager_pending_registration': 'contentsMask==2 only; full actual deferring-category snapshot replaces this client category after full audit/connection/lease checks; identity and target pid must equal the kernel-audited app pid; environment classified system|keyboardFocus by pinned getters; display hardwareIdentifier must equal the provider retained FBSDisplayConfiguration; scene token compared with the genuine FBSSceneIdentityToken from the provider workspace endpoint and recorded matched|mismatched|unavailable; CAContext id kept pending without render-server proof; no routing, observation, callback or reply; retired on close',
                        'first_semantic_operation': 'boolean subscription returns actual store snapshot only on success; unsupported requests refuse-and-invalidate',
                        'observer_boolean_subscription_implemented': True,
                        'method_result_scope': 'boolean subscription only; actual Manager-store copy, wire delivery unobserved',
                        'wire_reply_observed': False, 'client_callbacks_delivered': False,
                        'rules_applied': False, 'rules_resolved': False, 'policy_observations_from_registrations': False,
                        'actual_input': False, 'ui_passed': False}
                record['frontboard_host_scene'] = {'requested': True, 'genuine_ca_server': args.genuine_ca_server, 'attachment_supported': False,
                    'first_hosted_frame_requested': args.first_hosted_frame, 'render_id_is_seed': False, 'context_ownership_proven': False,
                    'first_frame_kernel_hard_watchdog_seconds': 25 if args.first_hosted_frame else None,
                    'late_hosted_frames': {'requested': True, 'offsets_after_first_copy_s': hosted_frame_offsets, 'max_samples': 3,
                                           'kernel_hard_watchdog_seconds': 25, 'continuous_presentation': False} if args.late_hosted_frames else None,
                    'follow_hosted_scene': {'requested': True, 'retains_all_accepted_diffs': True, 'no_render_shapes': ['count 0 -> ENODATA', 'other -> ENOTSUP'],
                                            'alignment_interpreted': False, 'render_id_is_seed': False,
                                            'settings_retention_independent_of_render_lane': True,
                                            'complete_metadata_record_max_bytes': 65536} if args.follow_hosted_scene else None,
                    'compose_hosted_scene': {'requested': True, 'policy': 'owned_portrait_identity_v1', 'new_policy_definition': True,
                                             'springboard_parity': False, 'orientation_set_before_scene_binding': 1,
                                             'max_layers': 64, 'truncation': False, 'offsets_after_first_copy_s': hosted_frame_offsets,
                                             'kernel_hard_watchdog_seconds': 25, 'snapshot_gate': 'C authority mutex nested inside framebuffer lease lock',
                                             'credit': 'host copied AND same_target_after', 'presentation_observed': False,
                                             'attachment_supported': False} if args.compose_hosted_scene else None,
                    'presentation_observed': False, 'normal_activation_qualified': False,
                    'lifecycle_driver': False, 'scope': 'Exclusive owned child, actual provider lease, first diff only'}
                if args.early_hosted_frame_clocks:
                    record['frontboard_host_scene']['sample_clock_plan'] = 'early-post-js-v1'
            record['uis_initialization'] = {'requested': True, 'framework_inputs': framework_inputs,
                'service': 'com.apple.frontboard.systemappservices',
                'supported_protocol': 'UISApplicationSupportXPCServerInterface',
                'supported_selector': 'initializeClientWithParameters:completion:',
                'scope': 'Configuration only for the independently authenticated owned child; observed nil parameters only.',
                'identity_source': 'Kernel audit trailer on exact804 lookup matched to actual parent clone PID; full token frozen before successful port reply and compared with genuine BS remote handle.',
                'producer': 'Genuine CADisplay-derived UISDisplayContext, UISDeviceContext and UISApplicationInitializationContext.',
                'scene_requests_supported': False, 'foreground_assertion_created': False,
                'activation_qualified': False, 'ui_passed': False, 'actual_input': False,
                'provider_only_environment': 'Flag and framework paths removed by DisplayHost before app fork/exec.'}
        if args.trace_native_events:
            env['DARLING_TRACE_KEVENT']='1'
        env.update(SIMULATOR_ROOT=env['DYLD_ROOT_PATH'], SIMULATOR_SHARED_RESOURCES_DIRECTORY='/Users/runner' if ssrd_home else '/shared-resources',
                   HOME='/Users/runner', CFFIXED_USER_HOME='/Users/runner')   # lab 2 C116 (above)
        # A simulator app's TMPDIR is its data container's tmp/ (CoreSimulator sets it at spawn).
        # Without it Foundation falls back to /var/tmp/, which the prefix lacks, and every
        # NSURLSession download task fails with ENOENT on its temp file (an asset module: no fonts).
        env['TMPDIR'] = '/Users/runner/tmp/'
        # lab 2 C53: launchd starts every job with PATH = _PATH_STDPATH unless the job sets one; the base environment had none, so an
        # app reading getenv("PATH") got NULL (MEASURED: Blink's ios_system initializeEnvironment, +[NSString stringWithCString:encoding:]
        # NULL cString -> uncaught exception in didFinishLaunching).
        env.setdefault('PATH', '/usr/bin:/bin:/usr/sbin:/sbin')   # launchd's _PATH_STDPATH
        keyboard = keyboard_in_app(runtime['runtime_root'], env.get('FEATUREFLAGS_DISABLED', ''))
        if keyboard:
            env['FEATUREFLAGS_DISABLED'] = record['keyboard_in_app'] = keyboard
        record['app_tmpdir'] = env['TMPDIR']
        record['application_home'] = {'logical_path': '/Users/runner', 'owned_path': str(Path(prefix) / 'Users/runner'),
            'context': 'Explicit simulated home required by the measured CoreFoundation warning; initially empty data directories.'}
        if record.get('resource_view'):
            env['SIMULATOR_ROOT'] = env['IPHONE_SIMULATOR_ROOT'] = '/Volumes/SystemRoot' + record['resource_view']['view_root']
            if record['resource_view'].get('dyld_root'):
                # Exact image copies let genuine bundleForClass resource lookup
                # use the additive view. Pinned-site authentication stays active.
                env['DYLD_ROOT_PATH'] = '/Volumes/SystemRoot' + record['resource_view']['dyld_root']
            if runtime_cache is None and env.get('LINUX_DISPLAY_FB_UIKITCORE'):
                # The view holds a copy of UIKitCore (resource_view.UIKITCORE_IMAGE_HASHES), and the library cache is built from the view. The
                # loader takes a library from the cache only for the file it was built from, so for the runtime's own file, the same bytes,
                # DisplayHost loaded all of UIKitCore beside the cache and wrote its data anew in every device.
                relative = 'System/Library/PrivateFrameworks/UIKitCore.framework/UIKitCore'
                copy = next((c for c in record['resource_view'].get('image_copies') or [] if c['relative'] == relative), None)
                seen = Path(record['resource_view'].get('dyld_root') or '/nowhere') / relative
                if copy and copy['sha256'] == framework_inputs['UIKitCore']['sha256'] and seen.is_file():
                    env['LINUX_DISPLAY_FB_UIKITCORE'] = '/Volumes/SystemRoot' + str(seen)
                    framework_inputs['UIKitCore']['path'] = str(seen)
                    env['LINUX_DISPLAY_CHECKED_FILES'] = env.get('LINUX_DISPLAY_CHECKED_FILES', '') + (checked_file(seen, copy['sha256'], sha) or '')
        if args.stable_simulator_root:
            # lab 2 L2-LS-0020: one simulator root per view generation. The generation view (L4-0052) is mounted at this launch's
            # prefix; its links are written for any <namespace>/dn-XXXXXXXX/p/runtime-resources, so a second read-only bind of the
            # same stored tree at <namespace>/sr-<key[:8]>/p/runtime-resources (same depth) resolves identically, and stays put
            # across launches. Only the SIMULATOR_ROOT text changes; dyld keeps the prefix view (DYLD_ROOT_PATH), and the stable
            # mount is the same inode tree, so no image gets a second identity.
            vg = (record.get('resource_view') or {}).get('view_generation')
            if not vg:
                raise RuntimeError('--stable-simulator-root needs the generation view (view cache): %r' % (record.get('view_cache'),))
            # lab 2 C19: the stable root is named by the LaunchServices content key (C19), so SIMULATOR_ROOT, and with it the seeded
            # store's key and simulator-root stamp, survive provider/core changes; the current generation's tree is (re)mounted there
            # (one launch at a time per namespace: LAUNCH.lock). Without a content key: the generation key, as before.
            stable_key = record.get('ls_content_key') or vg['key']
            stable = Path(prefix).parent.parent / ('sr-' + stable_key[:8]) / 'p' / 'runtime-resources'
            assert len(str(stable)) == len(str(Path(prefix) / 'runtime-resources'))
            view_cache_mod = load('runtime_view_cache', SRC / 'ui-runtime-inputs/view_cache.py')
            # Devices launching at the same moment (sharded flows; a fresh boot, since no mount survives a reboot) share this one
            # root. Each read "not mounted yet" and then mounted: one mount won and the others were refused ("target ... is not
            # empty", the launch dies before its first UI) or stacked a second mount. Check and mount under one lock; it is
            # released when the lock file is closed below (or when this launch process ends).
            home = Path(vg['home']) / 'runtime-resources'
            named_by = 'ls_content_key' if record.get('ls_content_key') else 'generation'   # lab 2 C19

            def attach_stable():
                """(mount info, state, fallback reason). Check and mount under the mount lock; a launch that ends up on the stable
                root then holds a shared lock on .sr-live-<key> for as long as this process lives, so the release of unused stable
                roots (frostline_views.release_stale_stable, at an update and at down --all) never unmounts one a device just reused."""
                lock_file = open(Path(prefix).parent.parent / ('.sr-lock-' + stable_key[:8]), 'a')
                try:
                    lock_end = time.monotonic() + 120
                    while True:
                        try:
                            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            break
                        except BlockingIOError:
                            if time.monotonic() > lock_end:
                                raise RuntimeError('another launch has held the stable simulator root lock for 120 s')
                            time.sleep(0.05)
                    result = view_cache_mod.mount_stable(home, stable, view_channel)
                    if result[1] != 'fallback':   # taken before the mount lock is let go: no window for the release to slip in
                        live_lock = open(Path(prefix).parent.parent / ('.sr-live-' + stable_key[:8]), 'a')
                        fcntl.flock(live_lock, fcntl.LOCK_SH)
                        globals().setdefault('_STABLE_LIVE_LOCKS', []).append(live_lock)
                    return result
                finally:
                    lock_file.close()

            mounted, state, fallback = attach_stable()
            if state == 'fallback' and args.standby_claim:
                # A standby needs the kept LaunchServices store of the stable root: wait for the holder to go (an update or down --all
                # releases unused roots), then ask again, instead of failing the claim at once.
                standby_end = time.monotonic() + 120
                while state == 'fallback' and time.monotonic() < standby_end:
                    time.sleep(5)
                    mounted, state, fallback = attach_stable()
                if state == 'fallback':
                    raise RuntimeError('a standby needs the shared stable view, held by another generation (%s); '
                                       'run frostline down --all, then retry' % fallback)
            if state == 'fallback':
                # Another generation's view holds the stable path (a stable root outlives its devices and a launch may not replace
                # it). This launch keeps its private root and its own LaunchServices store: it seeds from the runtime (about 3 to 8
                # minutes) and keeps nothing, so it neither reads nor writes the shared store, which belongs to the stable root.
                print('frostline: the shared stable view is held by another generation (%s): this launch uses its private view and '
                      'seeds LaunchServices itself (about 3 to 8 minutes)' % fallback, file=sys.stderr, flush=True)
                args.lsd_system_store = None
                record['stable_simulator_root'] = {'path': str(stable), 'state': 'fallback', 'reason': fallback, 'generation': vg['key'],
                                                   'named_by': named_by, 'lsd_store': 'private, not kept'}
            else:
                env['SIMULATOR_ROOT'] = env['IPHONE_SIMULATOR_ROOT'] = '/Volumes/SystemRoot' + str(stable)
                record['stable_simulator_root'] = {'path': str(stable), 'guest': env['SIMULATOR_ROOT'], 'state': state, 'mount': mounted,
                                                   'generation': vg['key'], 'named_by': named_by}
        record['effective_roots'] = {k: env.get(k) for k in ('SIMULATOR_ROOT', 'IPHONE_SIMULATOR_ROOT', 'DYLD_ROOT_PATH')}
        if args.launchd_job:
            # lab 2 L2-LS-0013: the simulator's LaunchServices keeps the runtime's system store in the shared resources directory
            # ($SIMULATOR_SHARED_RESOURCES_DIRECTORY/var/db/lsd/System-com.apple.LaunchServices-<version>-v2.csstore, CoreServices
            # _LSDefaults); lsd loads it at boot and saves it after a system-content seed (performSystemContentSave).
            guest_mkdir(guest_root(prefix), Path(prefix) / 'shared-resources/var/db/lsd', parents=True, exist_ok=True)
            if args.lsd_system_store:
                # lab 2 L2-LS-0014: the seeded system store is per runtime generation, as CoreSimulator keeps it per runtime: the first
                # launch seeds it (MEASURED ls14: lsd scans the genuine RuntimeRoot, ~3 min, then saves System-... and
                # SystemDataOnly-System-...csstore here); it is kept under --lsd-system-store, keyed by the runtime base layer receipt
                # and the core record (scan semantics), and later launches start lsd from a copy of it.
                lsdb = Path(prefix) / 'shared-resources/var/db/lsd'
                # lab 2 C19: keyed by runtime content (base layer receipt; SIMULATOR_ROOT names the LS content key) and LSD_SCAN_EPOCH,
                # not by the core record: a core rebuild no longer reseeds. LSD_SCAN_EPOCH is bumped when a Darling change alters what
                # lsd's scan can register (turn 5: C11/C12 volumes; before them no bundle container could be made).
                def lsd_runtime_stamp():   # canon4.12 r18 (C48): what P146 will put in SIMULATOR_RUNTIME_VERSION/BUILD_VERSION
                    if not record.get('resource_view'):
                        return {}
                    try:
                        sv = plistlib.loads((Path(runtime['runtime_root']) / 'System/Library/CoreServices/SystemVersion.plist').read_bytes())
                    except (OSError, ValueError):
                        return {}
                    return {'runtime_version': sv['ProductVersion'], 'runtime_build': sv['ProductBuildVersion']} \
                        if sv.get('ProductVersion') and sv.get('ProductBuildVersion') else {}
                key = hashlib.sha256(json.dumps({'runtime_base_layer_receipt': args.runtime_base_layer_receipt,
                                                 # /4: kept only from before any bundle is registered (lsd_system_store_start); /3 stores are not reused
                                                 'scan_epoch': lsd_scan_epoch(lsd_runtime_stamp()), 'schema': 'lsd-system-store/4',
                                                 'simulator_root': env.get('SIMULATOR_ROOT') if args.stable_simulator_root else 'per-launch',
                                                 # lab 2 C48: lsd stamps its store with SHA-256(SIMULATOR_ROOT, SIMULATOR_RUNTIME_VERSION,
                                                 # SIMULATOR_RUNTIME_BUILD_VERSION, CPU type) (CoreServices LSDBHeader::GetCurrentSimulatorRootHash)
                                                 # and discards a store with another stamp (-10817 WrongSimulatorHash, then a full rescan);
                                                 # MEASURED: lab 3 0203's version variables made every cached store wrong. Key on all of them.
                                                 # canon4.12 r18: P146 sets those variables later in this function, so key on the values it
                                                 # will export (the runtime's SystemVersion.plist, same nodevenv / resource-view conditions)
                                                 **lsd_runtime_stamp()},
                                                sort_keys=True).encode()).hexdigest()[:24]
                cdir = Path(args.lsd_system_store) / key
                cached = lsd_store_files(cdir) if (cdir / 'complete.json').is_file() else []
                if cached:
                    lsd_store_stage(guest_root(prefix), lsdb, cached, user=not args.guest_root)
                    record['lsd_system_store'] = {'source': 'cache', 'key': key, 'files': {f.name: sha(f) for f in cached}}
                else:
                    if args.standby_claim:   # lab 3 v193: a standby never saves a store a claimed app could have written into
                        raise RuntimeError('standby needs the kept LaunchServices system store of this runtime; run one plain up first')
                    record['lsd_system_store'] = lsd_system_store_seed(Path(prefix), lsdb, key, cdir)
                # lab 2 C58: this app's registration kept with the store
                if args.lsd_register_app and not args.standby_claim:   # lab 3 v193: no app store for a standby
                    akey = lsd_app_store_key(key, app, SRC, user=not args.guest_root)
                    adir = Path(args.lsd_system_store) / ('app-' + akey)
                    acached = lsd_store_whole(adir)
                    if acached and record['lsd_system_store']['source'] == 'cache' and (   # a seed registers after its system store is kept (lsd_system_store_start)
                            lsd_app_store_stage(guest_root(prefix), lsdb, acached, cached, user=not args.guest_root)):
                        record['lsd_app_store'] = {'source': 'cache', 'key': akey, 'app': str(Path(app).resolve()),
                                                   'files': {f.name: d for f, d in acached.items()}}
                    else:
                        threading.Thread(target=lsd_app_store_keep, args=(Path(prefix), lsdb, adir, akey, str(Path(app).resolve())),
                                         kwargs={'user': not args.guest_root}, daemon=True).start()
                        record['lsd_app_store'] = {'source': 'save', 'key': akey, 'cache': str(adir)}
                elif args.lsd_register_app and args.standby_store:   # the app that this warm phone waits for: read only, it saves none
                    adir = Path(args.lsd_system_store) / ('app-' + lsd_app_store_key(key, app, SRC, user=not args.guest_root))
                    with contextlib.suppress(FileNotFoundError):   # it went between the two looks
                        if (acached := lsd_store_whole(adir)) and (state := files_state(acached)) and (
                                lsd_app_store_stage(guest_root(prefix), lsdb, acached, cached, user=not args.guest_root)):
                            record['standby_lsd'] = {'app': str(Path(app).resolve()), 'state': state, 'system': str(cdir)}
        if args.launchd_job and not os.path.lexists(Path(prefix) / 'Volumes'):
            # lab 2 L2-LS-0011: the Darling host escape /Volumes/SystemRoot is virtual, but /Volumes itself is looked up on disk.
            # Apple's realpath() walks every component with getattrlist(FSOPT_NOFOLLOW), so it failed with ENOENT on "/Volumes" for
            # every host-escape path (MEASURED ls11: lsd's MobileInstallation "Failed to realpath .../RuntimeRoot/Applications/
            # CarPlaySettings.app : No such file or directory", 499 times; 0 apps scanned). The root gets the empty directory a
            # Darwin root has.
            (Path(prefix) / 'Volumes').mkdir(mode=0o755)
            # lab 2 L2-LS-0022: the escape root itself. Darling translates /Volumes/SystemRoot/<path>, but a lookup of exactly
            # /Volumes/SystemRoot falls through to <prefix>/Volumes/SystemRoot (MEASURED lsa12 strace: lsd lstat()ed it hundreds of
            # times, ENOENT, then "Error -43 registering path .../MobileCoreTypes.bundle" and every app registration failed),
            # because CoreServices and realpath() lstat every component. An empty directory there is what the walk expects.
            (Path(prefix) / 'Volumes/SystemRoot').mkdir(mode=0o755)
            record['prefix_volumes_directory'] = {'path': '/Volumes', 'escape_root': '/Volumes/SystemRoot',
                                                  'reason': 'realpath()/FSNode component walks of /Volumes/SystemRoot paths'}
        # lab 4 L4-0066 (diagnostic): --child-env FROSTLINE_CHILD_ENV_<NAME>=<value> reaches the app child only,
        # through the launcher's existing child-environment step (canon lab 3 0166). Recorded; absent: no change.
        child_env = dict(kv.split('=', 1) for kv in args.child_env)
        assert all(k.startswith('FROSTLINE_CHILD_ENV_') and len(k) > 20 for k in child_env), 'child env names FROSTLINE_CHILD_ENV_<NAME>'
        if child_env:
            env.update(child_env)
            record['child_env_passthrough'] = sorted(child_env)
        dyld_cache_leases = []
        dyld_cache_pending = None
        # Explicit disable dominates carry/generation switches, including direct runner callers.
        if runtime_cache is not None:   # every process maps this one: the app, the daemons, and DisplayHost with room for its hooks
            directory = '/Volumes/SystemRoot' + runtime_cache['directory']
            pins = load('dh_cache_pins', SRC / 'ui-runtime-inputs/dh_cache_pins.py')
            record['dh_cache_pins_source_sha256'] = sha(SRC / 'ui-runtime-inputs/dh_cache_pins.py')
            env.update(LINUX_CHILD_DYLD_CACHE_DIR=directory, LINUX_DAEMON_DYLD_CACHE='1', DYLD_SHARED_CACHE_DIR=directory,
                       DYLD_SHARED_REGION='private', LINUX_DISPLAYHOST_DYLD_CACHE='required',
                       LINUX_DISPLAYHOST_ISLANDS=pins.own_islands(runtime_cache['directory']))
            record['dyld_cache'] = {'state': 'admitted', 'own': True, 'key': runtime_cache['uuid'], 'directory': runtime_cache['directory'],
                                    'files': runtime_cache['files'], 'images': len(runtime_cache['images']), 'daemons': True}
            record['displayhost_cache'] = {'ok': True, 'state': 'mapped', 'islands': env['LINUX_DISPLAYHOST_ISLANDS']}
            preparation_stage('dyld-cache-admitted')
        elif args.dyld_cache_root is not None and fl_switch('FROSTLINE_DYLD_CACHE', 'on') != 'off':
            dyld_cache = load('runtime_dyld_cache', SRC / 'ui-runtime-inputs/dyld_cache.py')
            record['dyld_cache_source_sha256'] = sha(SRC / 'ui-runtime-inputs/dyld_cache.py')
            # lab 3 v75 (L3-0385): dyld_cache reads its switches from os.environ; on the installed route they come as
            # FROSTLINE_CHILD_ENV_<NAME> (fl_switch). Only those the caller set (dyld_cache's defaults; test_switch_forward.py)
            for _sw in ('FROSTLINE_DYLD_HEAL', 'FROSTLINE_DYLD_WITHDRAW', 'FROSTLINE_DYLD_CTIME_STRICT', 'FROSTLINE_DYLD_CARRY',
                        'FROSTLINE_DYLD_CARRY_LINEAGE', 'FROSTLINE_DYLD_PRUNE_KEEP_ROLLBACK', 'FROSTLINE_ROLLBACK_KIT_PATHS',
                        'FROSTLINE_MIN_FREE_GB'):
                if (_v := fl_switch(_sw, None)) is not None:
                    os.environ[_sw] = _v
            cache_view = env.get('DYLD_ROOT_PATH', '')

            def displayhost_cache_wanted():
                """lab 2 t176: --displayhost-dyld-cache (launch.py default since 4.38.1) / FROSTLINE_DISPLAYHOST_CACHE=1; nodhcache / =0 forces off.
                getattr: source-slice callers (tests) build args without these two flags"""
                want = fl_switch('FROSTLINE_DISPLAYHOST_CACHE', '1' if getattr(args, 'displayhost_dyld_cache', False) else '0')
                return not getattr(args, 'no_displayhost_dyld_cache', False) and want == '1'
            try:
                assert verdict_module is not None and _VERDICTS.enabled, 'a protected verdict store is required'
                assert (record.get('view_cache') or {}).get('state') in ('reused', 'built', 'built-concurrently'), 'no reusable resource view'
                assert cache_view.startswith('/Volumes/SystemRoot/'), 'no resource-view DYLD_ROOT_PATH'
                assert args.dyld_cache_tools is not None, 'no runtime tools'
                # the cached libdyld/libpthread TPIDRRO sites need a core whose mldr binds them (L4-0065)
                assert 'tpidrro-shared-cache' in core.get('capabilities', ()), 'core cannot bind cached TPIDRRO sites'
                cache_view = cache_view[len('/Volumes/SystemRoot'):]
                assert args.runtime_base_layer_receipt, 'no sealed runtime base layer (the runtime tools come with it)'
                cache_gen = dyld_cache.generation(runtime['manifest_sha256'], args.runtime_base_layer_receipt, record['view_cache']['key'],
                    {Path(r).name: files[r] for r in dyld_cache.HOST_REL},
                    dyld_cache.tools(args.dyld_cache_tools, sha, args.runtime_base_layer_receipt),
                    build['artifacts'][h.MLDR]['sha256'], files['usr/lib/dyld'])
                record['apple_runtime_cache_key'] = dyld_cache.key(cache_gen)
                view_binding = None   # lab 4 L4-0090: the mounted view generation this admission is bound to
                vg = (record.get('resource_view') or {}).get('view_generation') or {}
                if vg.get('key') and vg.get('identity'):
                    view_binding = {'key': vg['key'], 'identity': vg['identity']}
                def displayhost_cache(admitted):
                    """lab 2 t176: DisplayHost maps the admitted cache only when its pins hold on it (dh_cache_pins.py); else no change.
                    fix-1215: the self-check derives what DisplayHost needs from the sealed sources (SRC) and returns the island
                    reservations it proved; DisplayHost places its islands only there (LINUX_DISPLAYHOST_ISLANDS)."""
                    if not displayhost_cache_wanted():
                        return
                    try:
                        pins = load('dh_cache_pins', SRC / 'ui-runtime-inputs/dh_cache_pins.py')
                        record['dh_cache_pins_source_sha256'] = sha(SRC / 'ui-runtime-inputs/dh_cache_pins.py')
                        # the answer of the same cache (its receipt names every file's digest, checked above) in the same view for the
                        # same sources and tables: the check takes 90 ms of a start (MEASURED). Not for where the view
                        # is mounted: every start has a place of its own
                        kept = before = None
                        if view_binding:
                            name = 'dh-cache-pins:' + admitted['key']
                            reads = [str(SRC / d) for d in pins.DISPLAYHOST_SOURCES] + [str(pins.TABLES)]
                            kept, before = _VERDICTS.answer(name, [admitted['receipt_sha256'], view_binding,
                                                                   record['dh_cache_pins_source_sha256']], reads)
                        verdict = dict(kept, kept=True) if kept else pins.check(admitted['directory'], cache_view, SRC)
                        if before and verdict.get('ok') and not kept:
                            _VERDICTS.answer_record(name, before, reads, verdict)
                        islands = pins.islands_env(verdict) if verdict.get('ok') else None
                        if verdict.get('ok') and not islands:
                            verdict = dict(verdict, ok=False, reason='no island reservations in a passing verdict')
                    except Exception as error:   # the self-check itself failed: DisplayHost stays uncached
                        verdict = {'ok': False, 'reason': 'self-check error: %r' % (error,)}
                    record['displayhost_cache'] = dict(verdict, state='mapped' if verdict.get('ok') else 'uncached')
                    if verdict.get('ok'):
                        env['DYLD_SHARED_CACHE_DIR'] = '/Volumes/SystemRoot' + admitted['directory']
                        env['DYLD_SHARED_REGION'] = 'private'
                        env['LINUX_DISPLAYHOST_DYLD_CACHE'] = '1'   # launcher.c: daemons still follow LINUX_DAEMON_DYLD_CACHE alone
                        env['LINUX_DISPLAYHOST_ISLANDS'] = islands   # launcher.c keeps it from the app and every daemon
                cache_view_kind = 'xct' if getattr(args, 'xct', None) else 'app'   # xct-dyld-cache: no background build makes 'xct'
                cache_lock_wait_s = getattr(dyld_cache, 'BUILD_LOCK_WAIT_S', None) if args.dyld_cache_generate else None   # nobody waits for that start
                def admit_cache(carried=None):
                    admitted = dyld_cache.admit(args.dyld_cache_root, cache_gen, sha, verdict_module.protected,
                                                guest_roots + [Path(prefix)], cache_view, view_binding=view_binding,
                                                verdict_dir=args.verdict_cache if view_binding else None,
                                                read_only=overlay_doc is not None, lease_fds=dyld_cache_leases,
                                                view=cache_view_kind, lock_wait_s=cache_lock_wait_s)
                    admitted['host_links'] = dyld_cache.link_host(prefix, admitted['directory'])
                    admitted['root_links'] = dyld_cache.link_roots(prefix, cache_view)
                    env['LINUX_CHILD_DYLD_CACHE_DIR'] = '/Volumes/SystemRoot' + admitted['directory']
                    if args.daemon_dyld_cache:   # lab 4 L4-0074: the provider's daemons map the admitted cache too
                        env['LINUX_DAEMON_DYLD_CACHE'] = '1'
                    record['dyld_cache'] = dict(admitted, state='admitted', daemons=bool(args.daemon_dyld_cache),
                                                **({'carry': carried} if carried else {}))
                    displayhost_cache(admitted)
                def withdraw_refusal(error):
                    if (overlay_doc is not None or not isinstance(error, getattr(dyld_cache, 'RebuildRequired', ()))
                            or fl_switch('FROSTLINE_DYLD_WITHDRAW', '1') == '0'):
                        return None
                    try:
                        return dyld_cache.withdraw(args.dyld_cache_root, dyld_cache.key(cache_gen), error)
                    except OSError as withdraw_error:
                        return {'error': repr(withdraw_error)}

                try:
                    admit_cache()
                except Exception as error:
                    final = Path(args.dyld_cache_root) / dyld_cache.key(cache_gen)
                    first = {'state': 'not-admitted', 'key': final.name, 'reason': repr(error)}
                    record['dyld_cache'] = first
                    withdrawn = withdraw_refusal(error)
                    if withdrawn:
                        first['withdrawn'] = withdrawn
                    if overlay_doc is None and not isinstance(error, getattr(dyld_cache, 'CacheBusy', ())):
                        carried = recovery_failure = None
                        try:
                            missed = isinstance(error, getattr(dyld_cache, 'CacheAbsent', ()))
                            if (missed or not final.exists()) and hasattr(dyld_cache, 'carry') and fl_switch('FROSTLINE_DYLD_CARRY', '1') != '0':
                                view_home = ((record.get('resource_view') or {}).get('view_generation') or {}).get('home')
                                lineage = None
                                if view_home and (Path(view_home) / 'lineage.json').is_file():
                                    try:
                                        lineage = json.loads((Path(view_home) / 'lineage.json').read_text())
                                    except (OSError, ValueError):
                                        pass
                                carried = dyld_cache.carry(args.dyld_cache_root, cache_gen, sha, verdict_module.protected,
                                                           guest_roots + [Path(prefix)], cache_view, lineage=lineage,
                                                           wait_s=fl_switch('FROSTLINE_DYLD_CARRY_WAIT_S', ''), lock_wait_s=cache_lock_wait_s)
                                admit_cache(carried)
                            elif final.exists() and (missed or (isinstance(error, getattr(dyld_cache, 'RebuildRequired', ())) and not withdrawn)):
                                admit_cache()  # A winner may have published after the original refusal.
                        except Exception as recovery_error:
                            recovery_failure = recovery_error
                            recovery = dict(carried or {}, state='refused' if not carried else 'carried-not-admitted',
                                            reason=repr(recovery_error)[:600])
                            withdrawn = withdraw_refusal(recovery_error)
                            if withdrawn:
                                recovery['withdrawn'] = withdrawn
                            first['carry'] = recovery
                        if record['dyld_cache']['state'] == 'admitted':
                            record['dyld_cache']['first_admission'] = first
                        elif args.dyld_cache_generate and not final.exists():
                            dyld_cache_pending = cache_gen
                        elif cache_view_kind == 'xct' and recovery_failure is not None and hasattr(dyld_cache, 'note_miss') and not isinstance(
                                recovery_failure, (getattr(dyld_cache, 'CacheBusy', ()), getattr(dyld_cache, 'NoDonor', ()), OSError)):
                            # xct-dyld-cache: a refusal its next launch meets again (not busy, no donor, I/O); status and cache-ready report it
                            first['miss_noted'] = dyld_cache.note_miss(args.dyld_cache_root, cache_view_kind, final.name, first['carry']['reason'])
            except Exception as error:
                record['dyld_cache'] = {'state': 'unavailable', 'reason': repr(error)}
            preparation_stage('dyld-cache-' + record['dyld_cache']['state'])
            # fix-1215 (review P2): the switch asked for a cached DisplayHost but no admitted cache reached the pin self-check
            if 'displayhost_cache' not in record and displayhost_cache_wanted():
                record['displayhost_cache'] = {'ok': False, 'state': 'uncached', 'reason': 'no admitted cache (dyld cache %s)' % (
                    (record.get('dyld_cache') or {}).get('state') or 'unknown')}
        if args.runtime_additions is not None:
            # lab 2 C156: a leaf dlopen ("libobjc.dylib": rubicon-objc/Toga) falls back to the prefix's /usr/lib, not the view's;
            # link the view's usr/lib dylib names there, as a simulator's cache answers them (leaf_aliases.py; switch inside).
            leaf_aliases = load('runtime_leaf_aliases', SRC / 'ui-runtime-inputs/leaf_aliases.py')
            record['dyld_leaf_aliases'] = leaf_aliases.link(prefix, env.get('DYLD_ROOT_PATH', ''),
                                                            cached=(record.get('dyld_cache') or {}).get('state') == 'admitted',
                                                            enabled=fl_switch('FROSTLINE_DYLD_LEAF_ALIASES') != '0')
            record['dyld_leaf_aliases_source_sha256'] = sha(SRC / 'ui-runtime-inputs/leaf_aliases.py')
            if record.get('resource_view'):   # the libraries inserted below as /usr/lib/<name>, where dyld's root is not the view
                record['own_library_links'] = leaf_aliases.link_own(prefix, record['resource_view']['view_root'], env.get('DYLD_ROOT_PATH', ''))
        # lab 2 C157: CLI touches use the contact shape of Apple's synthetic touches (Recap: major radius 0.027, no minor/quality);
        # decoded XCTest contacts keep their own radius (iohid_touch_injector.m). FROSTLINE_TOUCH_FINGER=legacy = the old 5/7 finger.
        if fl_switch('FROSTLINE_TOUCH_FINGER', '') == 'legacy':
            env['LINUX_DISPLAY_TOUCH_FINGER'] = 'legacy'
        record['touch_finger'] = env.get('LINUX_DISPLAY_TOUCH_FINGER', 'recap')
        if args.securityd_init_guard:
            assert args.securityd_daemon, '--securityd-init-guard needs --securityd-daemon'
            guard = Path(prefix) / 'runtime-resources/usr/lib/libFrostlineSecuritydInitGuard.dylib'
            assert guard.is_file(), 'guard must be provisioned by runtime additions + receipt'
            env['LINUX_DISPLAY_SECURITYD_INSERT'] = '/usr/lib/libFrostlineSecuritydInitGuard.dylib'
            record['securityd_init_guard'] = {'sha256': sha(guard), 'scope': 'securityd only',
                'behaviour': 'retry genuine CKSyncEngine construction on SQLite BUSY with bounded asynchronous backoff; preflight waits; local SecItem calls unchanged'}
        guard = Path(prefix) / 'runtime-resources/usr/lib/libFrostlineNoMetalMap.dylib'
        assert guard.is_file(), 'map guard must be provisioned by runtime additions + receipt'
        env['LINUX_CHILD_MAP_GUARD'] = '/usr/lib/libFrostlineNoMetalMap.dylib'
        record['map_no_metal_guard'] = {'sha256': sha(guard), 'scope': 'app child only (with the UI observer)',
            'behaviour': '-[MLNMapView renderSync] returns NO when MTLCreateSystemDefaultDevice is nil (pinned MapLibre image d33ab09c, IMP +0xa32f8)'}
        if args.indium_metal:   # lab 3 0249 (EXPERIMENTAL, opt-in)
            lib = Path(prefix) / 'runtime-resources/usr/lib'
            need = ['libFrostlineIndiumMetal.dylib'] + ['frostline-vulkan/' + n for n in WEBGL_VULKAN]
            missing = ['/usr/lib/' + n for n in need if not (lib / n).is_file()]
            if missing:
                raise SystemExit('variant indiummetal: this kit does not provision the Indium Metal layer; the runtime additions lack '
                                 + ', '.join(missing) + '. Install a kit built with lab 3 0249 (frostline setup re-derives the '
                                 'additions), or launch without indiummetal.')
            indium = '/usr/lib/libFrostlineIndiumMetal.dylib'
            if 'indium_metal' in overlay_paths:
                relative = 'bin/libFrostlineIndiumMetal.dylib'
                destination = Path(prefix) / relative
                files[relative] = overlay.copy_to_prefix(overlay_paths['indium_metal'], destination, overlay_doc['artifacts']['indium_metal'])
                applied_overlays['indium_metal'] = files[relative]
                indium = '/' + relative
            inserts = env.get('FROSTLINE_CHILD_ENV_DYLD_INSERT_LIBRARIES')   # the launcher's child-only step (lab 3 0166)
            env['FROSTLINE_CHILD_ENV_DYLD_INSERT_LIBRARIES'] = indium + (':' + inserts if inserts else '')
            env['FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_VULKAN_DIR'] = str(lib / 'frostline-vulkan')
            if msl_requests:   # lab 3 v46 L3-0268: results are read there, requests go to its req/ (granted below)
                env['FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_MSL_CACHE'] = args.msl_cache
            record['indium_metal'] = {n: sha(lib / n) for n in need}
            if 'indium_metal' in overlay_paths:
                record['indium_metal']['libFrostlineIndiumMetal.dylib'] = files[relative]
            record['indium_metal']['scope'] = 'app child only (the app\'s own images; FROSTLINE_INDIUM_METAL_SCOPE=all for every image)'
        if args.webgl:   # webgl lane: the WebKit bridge in the app child reads the receipt (webgl_setup)
            if not args.webkit_bridge:
                raise SystemExit('--webgl needs --webkit-bridge')
            webgl_env, record['webgl'] = webgl_setup(
                control, record.get('resource_view'), record.get('runtime_additions'), os.environ.get('FROSTLINE_HOME'),
                overlay_source=overlay_paths.get('indium_metal'),
                overlay_digest=(overlay_doc or {}).get('artifacts', {}).get('indium_metal'), copy=overlay.copy_to_prefix if overlay is not None else None,
                msl_cache=args.msl_cache if msl_requests else None, uitest_target=(record.get('uitest_target_job') or {}).get('tag') == 'uitarget')
            env.update(webgl_env)
            if 'indium_metal' in overlay_paths:
                applied_overlays['indium_metal'] = record['webgl']['layer_sha256']
        # lab 2 C180: the layer outside the app child (launcher.c daemon_spawn, spawn_env.h): the UI test's app under test (needs
        # the uitarget job), and settings-icons: the hosted daemons launch.py's METAL_DAEMONS names. Each job takes the app child's FROSTLINE_INDIUM_*
        # settings from their FROSTLINE_CHILD_ENV_ form (inert in the runner, which does not load the layer).
        uind = getattr(args, 'uitarget_indium_metal', False) and (record.get('uitest_target_job') or {}).get('tag') == 'uitarget'
        assert re.fullmatch(r'([a-z0-9_]+(,[a-z0-9_]+)*)?', args.daemon_indium_metal or ''), args.daemon_indium_metal
        for key, var, value, scope in ([('uitarget', 'LINUX_DISPLAY_UITARGET_INDIUM_METAL', '/usr/lib/libFrostlineIndiumMetal.dylib',
                                         "the UI test's app under test (uitarget job), its own images")] if uind else []) + \
                ([('daemon', 'LINUX_DISPLAY_DAEMON_INDIUM_METAL', args.daemon_indium_metal, "the runtime's frameworks in those daemon jobs")]
                 if args.daemon_indium_metal else []):
            lib = Path(prefix) / 'runtime-resources/usr/lib'
            need = ['libFrostlineIndiumMetal.dylib'] + ['frostline-vulkan/' + n for n in ('libvulkan.so.1', 'libvulkan_lvp.so', 'lvp_icd.json')]
            if missing := ['/usr/lib/' + n for n in need if not (lib / n).is_file()]:
                raise SystemExit('%s indiummetal: this kit does not provision the Indium Metal layer; the runtime additions lack %s. '
                                 'Launch with noindiummetal or FROSTLINE_UITEST_INDIUM=0.' % (key, ', '.join(missing)))
            env[var] = value
            env.setdefault('FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_VULKAN_DIR', str(lib / 'frostline-vulkan'))
            if msl_requests:
                env.setdefault('FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_MSL_CACHE', args.msl_cache)
            record[key + '_indium_metal'] = dict({n: sha(lib / n) for n in need}, scope=scope, env=var + ' (launcher.c)')
        guard = Path(prefix) / 'runtime-resources/usr/lib/libFrostlineTLS19.dylib'
        assert guard.is_file(), 'TLS guard must be provisioned by runtime additions + receipt'
        env['LINUX_CHILD_TLS_GUARD'] = '/usr/lib/libFrostlineTLS19.dylib'
        # lab 2 C31: the provider-spawned daemons take the same guard (launcher.c daemon_spawn)
        env['LINUX_DISPLAY_DAEMON_TLS_GUARD'] = '/usr/lib/libFrostlineTLS19.dylib'
        # and DisplayHost itself (MEASURED lab 2 tp-sn-c: ~6,500 TLV-getter faults per 40 s cold launch in DisplayHost).
        # The launcher builds the app child's and every daemon's inserts explicitly, so nothing else inherits this.
        assert 'DYLD_INSERT_LIBRARIES' not in env, 'DisplayHost inserts already set'
        env['DYLD_INSERT_LIBRARIES'] = '/usr/lib/libFrostlineTLS19.dylib'
        record['tls_fast_guard'] = {'sha256': sha(guard),
                                    'scope': 'app child (with the UI observer) and every provider-spawned daemon (lab 2 C31)',
            'behaviour': 'pinned libdyld 4acd7af1 TLV getter +0x15668: the TPIDRRO read branches to an RX island that calls genuine pthread_getspecific'}
        # lab 3 v81 (review 4.35 F10): the Go TLS rewrite's kill switch reaches every process the guard is in. The app child
        # gets FROSTLINE_GO_TLS=0 from --child-env; DisplayHost's environment is the snapshot every provider-spawned daemon and
        # extension job starts from (launcher.c daemon_spawn, lab 2 C16), so it goes there too. FROSTLINE_CHILD_ENV_FROSTLINE_GO_TLS=0
        # reaches run.py in the environment on the installed route (child_env_passthrough), or as --child-env
        if '0' in (fl_switch('FROSTLINE_GO_TLS'), os.environ.get('FROSTLINE_CHILD_ENV_FROSTLINE_GO_TLS'),
                   child_env.get('FROSTLINE_CHILD_ENV_FROSTLINE_GO_TLS')):
            env['FROSTLINE_GO_TLS'] = '0'
            record['tls_fast_guard']['go_tls'] = 'off: app child, DisplayHost, every provider-spawned daemon and extension'
        # lab 4 L4-0081: DisplayHost damage history (on since canon4.12 r14: render only QuartzCore's damage since the presented
        # frame and keep the presented pixels elsewhere; a refused pin renders in full)
        # diagnostic tuning only; L4-0089: also from the caller's FROSTLINE_CHILD_ENV_<NAME> (launch.py passes no other variable)
        tune = {k: os.environ.get(k, child_env.get('FROSTLINE_CHILD_ENV_' + k)) for k in (
            'FROSTLINE_DAMAGE_PAD', 'FROSTLINE_DAMAGE_FLIP', 'FROSTLINE_DAMAGE_PREV',
            'FROSTLINE_DAMAGE_ANIM', 'FROSTLINE_DAMAGE_TOP', 'FROSTLINE_DAMAGE_SETTLE_MS') if k in os.environ or 'FROSTLINE_CHILD_ENV_' + k in child_env}
        env.update(tune)
        record['damage'] = {'tuning': tune, 'scope': 'DisplayHost only'}
        if args.sw_sdf_memo:   # lab 4 L4-0071
            env['FROSTLINE_SW_SDF_MEMO'] = '1'
            record['sw_sdf_memo'] = {'env': 'FROSTLINE_SW_SDF_MEMO=1', 'scope': 'DisplayHost only (genuine_ca_output.m startup)',
                                     'samplers': ['CA::OGL::SW::rect_sdf_sampler +0x10d0c0', 'CA::OGL::SW::supercircle_sdf_sampler +0x10d2a8']}
        # lab 2 C93: DisplayHost's render server leaves nodes it does not draw (hidden, inactive) out of their parent's blend group
        # (genuine_ca_output.m startup, sw_hidden_skip.h). Default on; FROSTLINE_HIDDEN_SKIP=0 (runner or FROSTLINE_CHILD_ENV_) is off.
        hidden_skip = os.environ.get('FROSTLINE_HIDDEN_SKIP', child_env.get('FROSTLINE_CHILD_ENV_FROSTLINE_HIDDEN_SKIP', '1'))
        if hidden_skip == '0':
            env['FROSTLINE_HIDDEN_SKIP'] = '0'
        record['hidden_skip'] = {'on': hidden_skip != '0', 'scope': 'DisplayHost only (genuine_ca_output.m startup)',
                                 'site': 'CA::Render::Updater::add_background_filters_ +0xe7ed8'}
        # lab 2 C94: secure contexts (a secure text field's keyboard) are drawn on DisplayHost's frame, like the Mac simulator's display
        # (sw_secure_display.h). Default on; FROSTLINE_SECURE_DISPLAY=0 (runner or FROSTLINE_CHILD_ENV_) keeps them off the frame.
        # lab 2 C106's host Home: DisplayHost's env starts empty (hello.base_env), so canon4.28 P294 passes FROSTLINE_HOST_HOME=0
        # (runner or FROSTLINE_CHILD_ENV_) on; canon4.29 (C110 reconciled with P294): as LINUX_DISPLAY_HOST_HOME=0, which display.c reads
        if fl_switch('FROSTLINE_HOST_HOME') == '0':
            env['LINUX_DISPLAY_HOST_HOME'] = '0'
        # active density r2: display.c writes the raw bootstrap request files to /frames/bootstrap/ (FRAMES stays small for
        # Darling's directory re-reads on every missed lookup); FROSTLINE_BOOTSTRAP_EVIDENCE_DIR=0 keeps /frames/bootstrap-<n>.msg
        if fl_switch('FROSTLINE_BOOTSTRAP_EVIDENCE_DIR') == '0':
            env['LINUX_DISPLAY_BOOTSTRAP_FLAT'] = '1'
        # #1169: the touch injector claims input plans with native Linux probes on a held /frames descriptor (plan_claim.h); 0 (runner or
        # FROSTLINE_CHILD_ENV_, so it also works on the installed route, where launch.py forwards every fl_switch name) keeps the original
        # path calls. DisplayHost's env starts empty (hello.base_env), so it is passed on here.
        plan_native = fl_switch('FROSTLINE_PLAN_NATIVE')
        if plan_native == '0':
            env['FROSTLINE_PLAN_NATIVE'] = '0'
        record['plan_native'] = {'on': plan_native != '0', 'scope': 'DisplayHost only (iohid_touch_injector.m plan claim)'}
        secure_display = os.environ.get('FROSTLINE_SECURE_DISPLAY', child_env.get('FROSTLINE_CHILD_ENV_FROSTLINE_SECURE_DISPLAY', '1'))
        if secure_display == '0':
            env['FROSTLINE_SECURE_DISPLAY'] = '0'
        record['secure_display'] = {'on': secure_display != '0', 'scope': 'DisplayHost only (genuine_ca_output.m startup)',
                                    'site': 'CA::Render::Update::allowed_in_update +0xdd484 (capture-class mask bit 0x2 rule)'}
        if args.sw_raster != 'off':   # lab 4 L4-0071
            env['FROSTLINE_SW_RASTER'] = args.sw_raster
            env['FROSTLINE_SW_RASTER_THREADS'] = str(pool_cpus)
            # active density r2: the pool's helpers block after each job (sw_raster_pool.h, FROSTLINE_SW_RASTER_WAIT=block, its default);
            # spin (runner or FROSTLINE_CHILD_ENV_) keeps the 4.37.11 spin-then-sleep pool. DisplayHost's env starts empty, so it is passed on.
            if fl_switch('FROSTLINE_SW_RASTER_WAIT', 'block') == 'spin':
                env['FROSTLINE_SW_RASTER_WAIT'] = 'spin'
            if args.sw_raster == 'pool' and pool_cpus < 2:   # lab 4 L4-0099: a 1-CPU budget has no helpers
                env['FROSTLINE_SW_RASTER'] = 'serial'
            record['sw_raster'] = {'env': 'FROSTLINE_SW_RASTER=%s' % env['FROSTLINE_SW_RASTER'], 'threads': env['FROSTLINE_SW_RASTER_THREADS'],
                                   'wait': env.get('FROSTLINE_SW_RASTER_WAIT', 'block'),
                                   'scope': 'DisplayHost only (genuine_ca_output.m startup)', 'quartzcore_sha256': '674b61f7dcdf75c4590b383ebcbf1d75a54d7f8ed726919732d44d37e8b9ec51',
                                   'site': 'CA::OGL::SW::draw_polygon +0x1057fc bl _dispatch_apply'}
        # canon4.4: the 50 ms hosted presentation clock (the verdict16 50 ms libdispatch fault is D29/D30)
        env['FROSTLINE_HOSTED_FRAME_PERIOD_MS'] = '50'
        if getattr(args, 'frame_step_ready', False):   # lab 3 v180 Wave 2A: DisplayHost's step page (genuine_ca_output.m)
            if TIME_PAGE.get('page') is None:
                raise SystemExit('--frame-step-ready needs --time-scale-live (the take holds the clocks on the live time page)')
            env['FROSTLINE_FRAME_STEP'] = '/frames/display.step'   # DisplayHost's ack file (it writes, the runner reads)
            # the control page and warden exist already (frame_step_prepare); the grid switch reaches every process,
            # hosted view services included
            grid_off = fl_switch('FROSTLINE_GLASS_HINT_GRID', '') == '0'
            ctl, warden = TIME_PAGE['page'].ctl_path, TIME_PAGE['page'].warden
            record['frame_step_ready'] = True
            record['frame_step_control'] = {'page': str(ctl), 'glass_grid': 'off' if grid_off else 'takes only',
                                            'warden_pid': warden.pid if warden else None, 'screens': TIME_PAGE['page'].screens}
            if fl_switch('FROSTLINE_FRAME_STEP_SAMPLE_TIMEOUT', '') == '0':   # lab 3 v185: DisplayHost's step sample bound off (v184)
                env['FROSTLINE_FRAME_STEP_SAMPLE_TIMEOUT'] = '0'
                record['frame_step_sample_timeout'] = 'off'
            sync_bound = fl_switch('FROSTLINE_FRAME_STEP_SYNC_BOUND', '')   # lab 3 v186: DisplayHost's take synchronize bound (ms, 0 = off)
            if sync_bound.isdigit() and int(sync_bound) <= 60000:
                env['FROSTLINE_FRAME_STEP_SYNC_BOUND'] = sync_bound
                record['frame_step_sync_bound_ms'] = int(sync_bound)
        if args.frame_pacing != 'off':   # lab 4 L4-0027
            if not 8.0 <= args.frame_pacing_hz <= 120.0:
                raise RuntimeError('--frame-pacing-hz must be 8..120')
            env['FROSTLINE_FRAME_PACING'] = args.frame_pacing
            env['FROSTLINE_HOSTED_FRAME_PERIOD_US'] = str(int(round(1e6 / args.frame_pacing_hz)))
            record['frame_pacing'] = {'mode': args.frame_pacing, 'hz': args.frame_pacing_hz, 'period_us': int(env['FROSTLINE_HOSTED_FRAME_PERIOD_US'])}
            # lab 4 L4-0094: the animation clock (renders at QuartzCore's next update time) is on by default with damage pacing;
            # FROSTLINE_ANIM_CLOCK=off (or FROSTLINE_CHILD_ENV_FROSTLINE_ANIM_CLOCK=off) restores the 1 s fallback clock (A/B only)
            ac = os.environ.get('FROSTLINE_ANIM_CLOCK', child_env.get('FROSTLINE_CHILD_ENV_FROSTLINE_ANIM_CLOCK'))
            if ac in ('on', 'off', 'settle'):
                env['FROSTLINE_ANIM_CLOCK'] = ac
            record['frame_pacing']['anim_clock'] = ac or 'on'
            # lab 4 L4-0094: ticks on an absolute grid (default); FROSTLINE_PACING_GRID=off restores the relative schedule (A/B only)
            pg = os.environ.get('FROSTLINE_PACING_GRID', child_env.get('FROSTLINE_CHILD_ENV_FROSTLINE_PACING_GRID'))
            if pg in ('on', 'off'):
                env['FROSTLINE_PACING_GRID'] = pg
            record['frame_pacing']['grid'] = pg or 'on'
            # lab 4 L4-0096: a touch-down/key-down makes the pacing clock sample every 2 ms until the response is presented
            # (default on); FROSTLINE_INPUT_BOOST=off disables it (A/B only)
            ib = os.environ.get('FROSTLINE_INPUT_BOOST', child_env.get('FROSTLINE_CHILD_ENV_FROSTLINE_INPUT_BOOST'))
            if ib in ('on', 'off'):
                env['FROSTLINE_INPUT_BOOST'] = ib
            record['frame_pacing']['input_boost'] = ib or 'on'
            # lab 4 L4-0094 diagnostic: FROSTLINE_CROP=x,y,w,h[,n] logs each presented frame's crop (frame strips); off by default
            crop = os.environ.get('FROSTLINE_CROP', child_env.get('FROSTLINE_CHILD_ENV_FROSTLINE_CROP'))
            if crop and re.fullmatch(r'\d+,\d+,\d+,\d+(,\d+)?', crop):
                env['FROSTLINE_CROP'] = crop
                record['frame_pacing']['crop'] = crop
        record['hosted_frame_period_ms'] = 50
        if args.frame_timing:
            env['FROSTLINE_FRAME_TIMING'] = '1'
            record['frame_timing'] = {'env': 'FROSTLINE_FRAME_TIMING=1', 'cap_lines': 8192}
        project_rollback_switches(fl_switch, env, record)   # lab 3 v176: one table, plain names, every consumer
        # lab 2 C177: DisplayHost's glass diagnostic switches are the runner's (this environment or --child-env), never files in
        # the guest tmp: FROSTLINE_GLASS_LENS / _VBLUR_ORIGINAL / _DIAG = 1, FROSTLINE_GLASS_DIAG_DIR=<abs dir>
        # (calibration tuning/dump/x-ray files). All off by default.
        gsw = {}
        for name, v in (('FROSTLINE_GLASS_LENS', fl_switch('FROSTLINE_GLASS_LENS', '')),   # literal names: launch.py forwards them
                        ('FROSTLINE_GLASS_VBLUR_ORIGINAL', fl_switch('FROSTLINE_GLASS_VBLUR_ORIGINAL', '')),
                        ('FROSTLINE_GLASS_DIAG', fl_switch('FROSTLINE_GLASS_DIAG', ''))):
            if v == '1':
                env[name] = gsw[name] = '1'
        gnat = fl_switch('FROSTLINE_GLASS_NATIVE', '')   # lab 2 t129: '1x' = the old 1x-upsampled native glass, '0' = none (A/B)
        if gnat in ('0', '1x'):
            env['FROSTLINE_GLASS_NATIVE'] = gsw['FROSTLINE_GLASS_NATIVE'] = gnat
        if fl_switch('FROSTLINE_GLASS_HINT_GRID', '') == '0':   # lab 3 v184: glass_ca.c's hint check on the old 100 ms throttle
            env['FROSTLINE_GLASS_HINT_GRID'] = gsw['FROSTLINE_GLASS_HINT_GRID'] = '0'
        gdir = fl_switch('FROSTLINE_GLASS_DIAG_DIR', '')
        if gdir.startswith('/') and '..' not in gdir and len(gdir) < 150:
            env['FROSTLINE_GLASS_DIAG_DIR'] = gsw['FROSTLINE_GLASS_DIAG_DIR'] = gdir
        record['glass_switches'] = gsw
        # canon4.2: iPhone 17 device identity, set by CoreSimulator at boot on a Mac (iPhone 17.simdevicetype,
        # profile.plist + capabilities.plist of the iPhone 17 device type). The sim libMobileGestalt reads
        # SIMULATOR_DEVICE_NAME / SIMULATOR_MODEL_IDENTIFIER / SIMULATOR_CAPABILITIES; the capabilities plist is a runtime
        # addition (receipt-bound). Its ScreenDimensionsCapability states the owned 1x screen (402x874, scale 1), so
        # DisplayHost's SIMULATOR_MAINSCREEN_* stay the only screen inputs.
        caps = Path(prefix) / 'runtime-resources' / 'Library/Frostline/DeviceTypes/iPhone-17/capabilities.plist'
        # device-sizes step 1: with a device profile the name, model, product class and the capabilities record come from the
        # profile. The record is the kit's iPhone 17 record with the profile's per-size answers (device_capabilities), written
        # read-only into this run and read by the device through /Volumes/SystemRoot.
        dev_name = device_profile['identity']['simulator_device_name'] if device_profile else 'iPhone 17'
        dev_model = device_profile['identity']['model_identifier'] if device_profile else 'iPhone18,3'
        dev_class = device_profile['identity']['product_class'] if device_profile else 'V57'
        if record.get('resource_view') and caps.is_file():
            caps_guest = env['SIMULATOR_ROOT'] + '/Library/Frostline/DeviceTypes/iPhone-17/capabilities.plist'
            provisioning = 'runtime additions'
            if device_profile:
                generated = run / 'device-capabilities.plist'
                generated.write_bytes(plistlib.dumps(profiles.capabilities(plistlib.loads(caps.read_bytes()), device_profile),
                                                     fmt=plistlib.FMT_XML, sort_keys=True))
                os.chmod(generated, 0o444)
                caps_guest, provisioning = '/Volumes/SystemRoot' + str(generated), 'generated from the device profile'
                caps = generated
            env.update(SIMULATOR_DEVICE_NAME=dev_name, SIMULATOR_MODEL_IDENTIFIER=dev_model,
                       SIMULATOR_CAPABILITIES=caps_guest, SIMULATOR_LEGACY_ASSET_SUFFIX=profiles.asset_suffix(device_profile))
            record['device_identity'] = {'name': dev_name, 'model': dev_model, 'capabilities': env['SIMULATOR_CAPABILITIES'],
                                         'capabilities_sha256': sha(caps), 'provisioning': provisioning}
            # lab 2 C46: CoreSimulator also exports the device type's screen pitch; the sim libMobileGestalt answers main-screen-pitch
            # only from SIMULATOR_MAINSCREEN_PITCH. Unset, UIScreen _nativePointsPerMillimeter is 0 and every millimetre-sized
            # UIKit metric collapses (MEASURED: the keyboard dock's emoji/dictation buttons 0x0 at x=0, glyph clipped).
            # The value is the device type's own ScreenDimensionsCapability pitch, for the screen scale it states.
            dims = plistlib.loads(caps.read_bytes()).get('capabilities', {}).get('ScreenDimensionsCapability', {})
            if device_profile:   # device-sizes step 1: the profile's pitch at 3x (Mac 460; the default keeps 459 = 153 x 3)
                n = args.screen_scale if args.genuine_ca_server else 1
                env['SIMULATOR_MAINSCREEN_PITCH'] = '%g' % round(device_profile['identity']['main_screen_pitch_at_scale_3'] * n / 3)
                record['device_identity']['main_screen_pitch'] = {'env': 'SIMULATOR_MAINSCREEN_PITCH=' + env['SIMULATOR_MAINSCREEN_PITCH'],
                                                                  'source': 'device profile main_screen_pitch_at_scale_3'}
            elif isinstance(dims.get('main-screen-pitch'), (int, float)) and dims['main-screen-pitch'] > 0:
                # lab 3 v126: the plist states the 1x screen (pitch 153 = 460 ppi / 3); apps told scale N get N x that pitch,
                # or UIKit's millimetre metrics shrink N-fold (pitch / scale = points per inch)
                n = args.screen_scale if args.genuine_ca_server else 1
                stated = dims.get('main-screen-scale') if isinstance(dims.get('main-screen-scale'), (int, float)) and dims.get('main-screen-scale') > 0 else 1
                env['SIMULATOR_MAINSCREEN_PITCH'] = '%g' % round(dims['main-screen-pitch'] * n / stated)
                record['device_identity']['main_screen_pitch'] = {'env': 'SIMULATOR_MAINSCREEN_PITCH=' + env['SIMULATOR_MAINSCREEN_PITCH'],
                                                                  'source': 'capabilities ScreenDimensionsCapability main-screen-pitch'}
            # lab 3 0203 (verdict31): the rest of what CoreSimulator puts in every sim process's environment. CMCapture
            # (FigCaptureGetModelSpecificName) reads SIMULATOR_PRODUCT_CLASS and passes it to +[NSString stringWithCString:];
            # unset, every AVCaptureSession init threw NSInvalidArgumentException (MEASURED: HorizonCamera, wave-2 l3-613).
            # productClass V57 is the iPhone 17.simdevicetype profile.plist value, the
            # same device type as the name/model above; runtime version and build come from the runtime's SystemVersion.plist.
            import plistlib as _plistlib, uuid as _uuid
            _sv = {}
            try:
                _sv = _plistlib.loads((Path(runtime['runtime_root']) / 'System/Library/CoreServices/SystemVersion.plist').read_bytes())
            except (OSError, ValueError):
                pass
            _udid = str(_uuid.uuid4()).upper()
            env.update(SIMULATOR_PRODUCT_CLASS=dev_class, SIMULATOR_ARCHS='arm64', SIMULATOR_UDID=_udid)
            if _sv.get('ProductVersion') and _sv.get('ProductBuildVersion'):
                env.update(SIMULATOR_RUNTIME_VERSION=_sv['ProductVersion'], SIMULATOR_RUNTIME_BUILD_VERSION=_sv['ProductBuildVersion'],
                           SIMULATOR_VERSION_INFO='Frostline - Device: %s (%s) - Runtime: iOS %s (%s) - DeviceType: %s'
                           % (dev_name, _udid, _sv['ProductVersion'], _sv['ProductBuildVersion'], dev_name))
            record['device_identity']['environment_0203'] = {k: env[k] for k in ('SIMULATOR_PRODUCT_CLASS', 'SIMULATOR_ARCHS', 'SIMULATOR_UDID')
                                                             if k in env}
        else:
            record['device_identity'] = {'absent': 'no resource view or no ' + 'Library/Frostline/DeviceTypes/iPhone-17/capabilities.plist' + ' in the runtime additions'}
        args.posture = args.posture or ((device_profile or {}).get('family') == 'dual-panel' and device_profile.get('posture')) or None
        if args.posture:
            points = device_profile['screen']['points'] if device_profile else POSTURE_SCREEN_PT
            line = profiles.posture_line(device_profile, args.posture, 0) if device_profile and profiles.screens(device_profile) else None
            record['scene_regions'] = scene_regions_entry(args, runtime['runtime_root'], env, Path(prefix) / 'frames', screen=points, line=line)
            if line and record.get('xct'):   # uitest_hinge.h: XCUIDevice.shared.hinge folds the phone
                env['FROSTLINE_CHILD_ENV_FROSTLINE_POSTURES'] = profiles.posture_words(device_profile)
        # glass-parity 0016 (lab 2) and device-sizes step 1: the display corner radius granted to the app scene is the device
        # profile's, else 62 (the iPhone 17 simulator, MEASURED on the Mac)
        corner_radius = float(device_profile['chrome']['display_corner_radius']) if device_profile else 62.0
        env['FROSTLINE_SCENE_CORNER_RADIUS'] = '%g' % corner_radius
        record['scene_corner_radius'] = {'env': 'FROSTLINE_SCENE_CORNER_RADIUS=%g' % corner_radius, 'setter': 'UIMutableApplicationSceneSettings setCornerRadiusConfiguration:',
                                         'origin': ('device profile %s display_corner_radius' % device_profile['id']) if device_profile
                                                   else 'iPhone 17 capabilities.plist DeviceCornerRadius 62.0'}
        if args.user_interface_style:
            env['FROSTLINE_SCENE_USER_INTERFACE_STYLE'] = args.user_interface_style
            record['scene_user_interface_style'] = {'env': 'FROSTLINE_SCENE_USER_INTERFACE_STYLE=' + args.user_interface_style,
                                                    'setter': 'UIMutableApplicationSceneSettings setUserInterfaceStyle:',
                                                    'origin': 'SpringBoard scene-settings appearance (simctl ui appearance)'}
        if (record.get('xct') or {}).get('ui_target'):   # uitest_appearance.h: XCUIDevice.shared.appearance changes the phone
            env['FROSTLINE_CHILD_ENV_FROSTLINE_UITEST_APPEARANCE'] = args.user_interface_style or 'light'
        # lab 3 v55 L3-0306: the host launches the scene foreground-inactive (systemAnimation) and activates it after the
        # app's first commit, as SpringBoard does.
        record['scene_launch'] = 'inactive-then-active-after-first-commit'
        record['keyboard_hosting'] = not args.no_keyboard_hosting   # canon4.11: default on (P109 opt-in removed)
        if args.no_keyboard_hosting:   # canon4.10 P106
            env['FROSTLINE_KEYBOARD_HOSTING'] = '0'
            record['keyboard_hosting'] = False
        # device-sizes step 1: the subtype and island rect are the device profile's (default 2622 and 138.33,14 125.34x36.67)
        env['FROSTLINE_UIS_DISPLAY_EDGE'] = profiles.display_edge(device_profile)
        record['uis_display_edge'] = {'env': 'FROSTLINE_UIS_DISPLAY_EDGE=' + env['FROSTLINE_UIS_DISPLAY_EDGE'],
            'setters': 'UISMutableDisplayContext setDisplayEdgeInfo: (+[UISApplicationSupportDisplayEdgeInfo defaultDisplayEdgeInfoForceInsets:YES]), '
                       'setExclusionArea: (UISDisplaySingleRectShape), setArtworkSubtype:',
            'origin': 'artwork subtype: iPhone 17 capabilities.plist; island rect: Mac sim iPhone 17 01-home-top@3x.png black pill / 3; '
                      'edge values: UIKitServices 23F77 subtype table (0xa3e)'}
        # lab 2 C90: the launch interface orientation SpringBoard grants. An app whose Info.plist does not list Portrait (a
        # landscape-only game) is launched in a landscape orientation it supports; DisplayHost rotates the scene onto the
        # portrait display and maps touches back, as on the Mac simulator (MEASURED Mac iPhone 17, Panda Nap: LandscapeLeft + LandscapeRight listed,
        # launched LandscapeRight). Apps that list Portrait (or list nothing) keep 1: nothing changes for them.
        # FROSTLINE_LAUNCH_ORIENTATION=portrait (runner env) keeps 1 for every app.
        # lab 2 C98: also as FROSTLINE_CHILD_ENV_FROSTLINE_LAUNCH_ORIENTATION (frostline up passes only child env through).
        _cenv = dict(kv.split('=', 1) for kv in (args.child_env or []) if '=' in kv)
        record['launch_orientation'] = launch_orientation(app, os.environ.get('FROSTLINE_LAUNCH_ORIENTATION',
                                                          _cenv.get('FROSTLINE_CHILD_ENV_FROSTLINE_LAUNCH_ORIENTATION', '')),
                                                          env.get('FROSTLINE_SCREEN_IDIOM', 'phone'))
        if record['launch_orientation']['orientation'] != 1:
            env['FROSTLINE_SCENE_INTERFACE_ORIENTATION'] = str(record['launch_orientation']['orientation'])
        if device_profile and profiles.screens(device_profile):   # what the app lists: started on the inner screen it does not say so itself
            env['FROSTLINE_SCENE_ORIENTATIONS'] = listed_orientations(record['launch_orientation'])
        # lab 2 C98: runtime rotation (host_scene.m answers the app's client-settings orientation request with a scene
        # settings update; the compositor, touch injector and ui-tree follow). Default on; FROSTLINE_RUNTIME_ROTATION=0 = off.
        _rot = os.environ.get('FROSTLINE_RUNTIME_ROTATION', _cenv.get('FROSTLINE_CHILD_ENV_FROSTLINE_RUNTIME_ROTATION', '1'))
        env['FROSTLINE_RUNTIME_ROTATION'] = '0' if _rot == '0' else '1'
        record['runtime_rotation'] = {'on': _rot != '0', 'env': 'FROSTLINE_RUNTIME_ROTATION=0 = off'}
        _mode = os.environ.get('FROSTLINE_SCENE_ORIENTATION_MODE', _cenv.get('FROSTLINE_CHILD_ENV_FROSTLINE_SCENE_ORIENTATION_MODE', ''))
        if _mode:
            env['FROSTLINE_SCENE_ORIENTATION_MODE'] = _mode
            record['runtime_rotation']['orientation_mode'] = _mode
        _sa = device_profile['chrome']['safe_area_portrait'] if device_profile else {'top': 62, 'bottom': 34}
        # lab 3 v168: the third field is the landscape bottom (host_scene.m sets it as the scene's home-affordance allowance,
        # which is what UIKit 23F77 returns as a landscape window's safeAreaInsets.bottom; Mac iOS 26.5: 20 on every size)
        _lb = device_profile['chrome'].get('safe_area_landscape', {}).get('bottom', 20) if device_profile else 20
        env['FROSTLINE_SCENE_SAFE_AREA'] = '%g,%g,%g' % (_sa['top'], _sa['bottom'], _lb if _sa['bottom'] > 0 else 0)
        record['scene_safe_area'] = {'env': 'FROSTLINE_SCENE_SAFE_AREA=' + env['FROSTLINE_SCENE_SAFE_AREA'],
                                     'setter': 'UIMutableApplicationSceneSettings setSafeAreaInsetsPortrait:',
                                     'origin': 'Mac reference layer dump (iPhone 17, iOS 26.5): header at y 62, UITabBar 83 = 49 + 34'}
        # lab 3 v47 L3-0270: SpringBoard grants the status bar height with the safe area (Mac iPhone 17 iOS 26.5:
        # UIStatusBarManager statusBarFrame height 54, CompatProbe uikit.safe-area-statusbar)
        env['FROSTLINE_SCENE_STATUS_BAR_HEIGHT'] = '%g' % (device_profile['chrome']['status_bar_height'] if device_profile else 54)
        record['scene_status_bar'] = {'env': 'FROSTLINE_SCENE_STATUS_BAR_HEIGHT=' + env['FROSTLINE_SCENE_STATUS_BAR_HEIGHT'],
                                      'setters': 'UIMutableApplicationSceneSettings setStatusBarHeight:, setDefaultStatusBarHeight:forOrientation:'}
        app_arguments = list(xct['arguments']) if xct else []
        if args.app_argument:
            app_arguments += list(args.app_argument)
            record['app_arguments_extra'] = list(args.app_argument)
        if launch_secrets['args'] is not None:   # canon4.26 goal 2: --app-arg/--secret-arg in order (save() redacts the values)
            launch_secrets['app_offset'] = len(app_arguments)   # where the secret positions start in app_arguments
            # metal-16: the secret positions as placeholders; the values reach only the app's mldr (DisplayHost's file, or the
            # direct exec's own environment)
            app_arguments += place_secret_args(launch_secrets, prefix, env, channel=guard_guest_launch)
            record['app_arguments_extra'] = recorded_launch_args(launch_secrets)
        if launch_secrets['env'] and guard_guest_launch:   # canon4.26: never in DisplayHost's environment (its daemons dump theirs to frames/*-spawn-env.txt)
            env['FROSTLINE_SECRET_ENV_FILE'] = write_child_env(prefix, launch_secrets)   # launcher.c: read, then unlinked
        if args.language is not None:
            app_arguments += language_arguments(args.language, args.locale)
            record['launch_locale'] = {'language': args.language, 'locale': args.locale,
                'mechanism': 'Genuine Foundation command-line argument domain; no preference API replacement or daemon reply.',
                'reference': 'https://developer.apple.com/library/archive/documentation/MacOSX/Conceptual/BPInternational/TestingYourInternationalApp/TestingYourInternationalApp.html'}
        def install_provider(role, source, destination):
            if role in overlay_paths:
                applied_overlays[role] = overlay.copy_to_prefix(overlay_paths[role], destination, overlay_doc['artifacts'][role])
            else:
                shutil.copyfile(source, destination)

        def provider_dylib(role, source, name, cflags, libs=(), more=()):   # a provider library: compiled + linked (same step names and argv as before) unless overlaid, copied to /bin/<name>
            obj, lib, dest = run / (source.stem + '.o'), run / name, Path(prefix) / 'bin' / name
            objs = [*more, obj]   # more: objects of other sources, already compiled; first, so that their initializers run first
            if role not in overlay_paths:
                command(role.replace('_', '-') + '-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator', '-isysroot', sdk] + cflags + ['-Wall', '-Wextra', '-c', source, '-o', obj])
                command(role.replace('_', '-') + '-link', [lane_root/lane['ld'], '-dylib', '-arch', 'arm64', '-platform_version', 'ios-simulator', '15.1', '26.5', '-syslibroot', sdk,
                        '-undefined', 'error', '-twolevel_namespace', '-install_name', '/bin/' + name, *objs, '-o', lib, '-lSystem'] + list(libs))
            install_provider(role, lib, dest)
            files['bin/' + name] = sha(dest)

        def app_code_objects(prefix, role, library, pieces):   # objects of linux-ui-observer for a library other than the observer; they stand first in its link
            objs = []
            for piece, flags in pieces.items():
                source, obj = SRC / 'linux-ui-observer' / piece, run / ('%s_%s.o' % (prefix, Path(piece).stem))
                if role not in overlay_paths:
                    command(obj.stem.replace('_', '-') + '-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator', '-isysroot', sdk,
                            *flags, '-g', '-Wall', '-Wextra', '-c', source, '-o', obj])
                record.setdefault('app_code_pieces', []).append({'source': piece, 'source_sha256': sha(source), 'embedded_in': library})
                objs.append(obj)
            return objs

        bootstrap = None   # the verified DisplayHost image that receives the nested guest ruleset
        guest_policy = None
        if guard_guest_launch:
            # These names identify the real private registry and app; libxpc's
            # own initializer decides availability from the inherited right.
            env.update(XPC_SIMULATOR_LAUNCHD_NAME='dev.frostline.ios-linux.display.bootstrap',
                       XPC_SERVICE_NAME=receipt['bundle_id'])
            # lab 2 C18: the provider's own copy of the app's bundle id (launchd job attributes, FrontBoard open-application);
            # XPC_SERVICE_NAME is moved to the child at exec.
            env['LINUX_DISPLAY_APP_BUNDLE_ID'] = receipt['bundle_id']
            if args.uis_initialization:
                # BoardServices is now initialized in the owned provider too.
                # Supply the application's exact service-name input only after
                # provider startup, immediately before the ordinary child exec.
                env['LINUX_DISPLAY_UIS_CHILD_XPC_SERVICE_NAME'] = env.pop('XPC_SERVICE_NAME')
                record['uis_initialization']['app_service_name_delivery'] = 'Exact receipt bundle id deferred until provider initialization completes; child XPC_SERVICE_NAME remains unchanged.'
            lane = h.LOCK['compiler']; lane_root = Path(native); sdk = lane_root / lane['sdk']
            provider_sources = SRC / 'arm-display'
            # lab 2 C56: "does this hosted job run UIKit" from the job's own dyld add-image callback (sees shared-cache and
            # dlopen()ed images; /proc maps does not once the dyld cache is admitted, lab 4 L4-0110)
            um_source = SRC / 'linux-uikit-mark/uikit_mark.c'
            provider_dylib('uikit_mark', um_source, 'LinuxUIKitMark.dylib', ['-O2'])
            um_dir = Path(prefix) / '.frostline-uikit'
            shutil.rmtree(um_dir, ignore_errors=True); um_dir.mkdir()
            env['LINUX_DISPLAY_DAEMON_UIKIT_MARK'] = '/bin/LinuxUIKitMark.dylib'
            record['daemon_uikit_mark'] = {'source_sha256': sha(um_source), 'dylib': '/bin/LinuxUIKitMark.dylib', 'markers': str(um_dir),
                'scope': 'provider-spawned jobs'}
            # lab 2 t133: SimFramebufferClient needs SIMULATOR_FRAMEBUFFER_FRAMEWORK (set by CoreSimulator on a Mac); unset, its
            # SFB* calls tail-call themselves forever (Settings > Developer hung). A stub that answers "no framebuffer server".
            # FROSTLINE_SIM_FRAMEBUFFER_STUB=0 = off; an explicit FROSTLINE_CHILD_ENV_SIMULATOR_FRAMEBUFFER_FRAMEWORK wins.
            if fl_switch('FROSTLINE_SIM_FRAMEBUFFER_STUB', '1') != '0' and 'FROSTLINE_CHILD_ENV_SIMULATOR_FRAMEBUFFER_FRAMEWORK' not in env:
                sfb_source = SRC / 'sim-framebuffer-stub/sfb_stub.c'
                provider_dylib('sim_framebuffer', sfb_source, 'FrostlineSimFramebuffer.dylib', ['-O2'])
                env['FROSTLINE_CHILD_ENV_SIMULATOR_FRAMEBUFFER_FRAMEWORK'] = '/bin/FrostlineSimFramebuffer.dylib'
                record['sim_framebuffer_stub'] = {'source_sha256': sha(sfb_source), 'dylib': '/bin/FrostlineSimFramebuffer.dylib',
                    'scope': 'app child'}
            # lab 4 L4-0139 (lab 3 verdict47 §2): -[AXIPCClient connectWithError:] looked up the unhosted
            # com.apple.accessibility.AXBackBoardServer 100-999 times per iSH launch, mostly from its WebContent helpers, and one
            # lost reply stalls a main thread. The cache answers a known-unhosted or already-failed AX service at once. App child
            # (launcher.c, with the observer), the WebKit helpers (webkit_bridge.m keeps it) and every provider-spawned job.
            ax_source = SRC / 'app-runner/ax_lookup_cache.m'
            provider_dylib('ax_lookup_cache', ax_source, 'LinuxAXLookupCache.dylib', ['-fobjc-arc', '-fblocks', '-O2'], ['-lobjc', '-framework', 'Foundation'])
            env['LINUX_CHILD_AX_LOOKUP_CACHE'] = env['LINUX_DISPLAY_DAEMON_AX_LOOKUP_CACHE'] = '/bin/LinuxAXLookupCache.dylib'
            # lab 2 t70 C182: and in kbd it makes the first input manager's autofill singleton at start; FROSTLINE_KBD_WARM=0
            # = off (installed route: FROSTLINE_CHILD_ENV_FROSTLINE_KBD_WARM=0)
            if fl_switch('FROSTLINE_KBD_WARM') == '0':
                env['LINUX_DISPLAY_KBD_WARM'] = '0'
            record['ax_lookup_cache'] = {'source_sha256': sha(ax_source), 'dylib': '/bin/LinuxAXLookupCache.dylib',
                'scope': 'app child, its WebKit helpers, provider-spawned jobs',
                'unhosted': os.environ.get('FROSTLINE_AX_UNHOSTED', 'com.apple.accessibility.AXBackBoardServer'),
                'ttl_s': os.environ.get('FROSTLINE_AX_NEGCACHE_TTL_S', '600')}
            if env.get('LINUX_DISPLAY_DAEMON_IDENTITY'):   # lab 2 C105: launchd UserName (job_identity.c)
                jid_source = SRC / 'app-runner/job_identity.c'
                provider_dylib('job_identity', jid_source, 'FrostlineJobIdentity.dylib', ['-O2'])
                record['launchd_job_users']['source_sha256'] = sha(jid_source)
            if args.network_state:   # lab 2 t143 (network_state.c): inserted into configd_sim only (launcher.c)
                if 'com.apple.configd_sim' not in args.launchd_job:
                    raise RuntimeError('--network-state needs --launchd-job or --launchd-demand-job com.apple.configd_sim')
                ns_source = SRC / 'app-runner/network_state.c'
                provider_dylib('network_state', ns_source, 'FrostlineNetState.dylib', ['-O2'], ['-framework', 'CoreFoundation'])
                env['LINUX_DISPLAY_CONFIGD_INSERT'] = '/bin/FrostlineNetState.dylib'
                ns_poll, ns_kind = fl_switch('FROSTLINE_NETSTATE_POLL_S', '5'), fl_switch('FROSTLINE_NETSTATE_KIND', 'wifi')
                assert re.fullmatch(r'[0-9]{1,4}', ns_poll) and ns_kind in ('wifi', 'ethernet'), (ns_poll, ns_kind)
                env['FROSTLINE_NETSTATE_POLL_S'], env['FROSTLINE_NETSTATE_KIND'] = ns_poll, ns_kind
                record['network_state'] = {'source_sha256': sha(ns_source), 'dylib': '/bin/FrostlineNetState.dylib', 'job': 'com.apple.configd_sim',
                    'blocked_plugin': 'com.apple.SystemConfiguration.SimulatorSupport', 'interface': 'en0 = the host IPv4 default-route interface',
                    'kind': ns_kind, 'poll_s': int(ns_poll), 'log': 'frames/configd_sim.stderr (FROSTLINE_NETSTATE lines)'}
            if args.ax_systemwide_server:   # lab 2 C105
                axsw_source = SRC / 'app-runner/ax_systemwide.m'; axsw_obj = run / 'ax_systemwide.o'; axsw_bin = run / 'FrostlineAXSystemWide'
                if 'ax_systemwide' not in overlay_paths:
                    command('ax-systemwide-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                            '-isysroot', sdk, '-fobjc-arc', '-fblocks', '-O2', '-Wall', '-Wextra', '-c', axsw_source, '-o', axsw_obj])
                    command('ax-systemwide-link', [lane_root/lane['ld'], '-execute', '-arch', 'arm64', '-platform_version',
                            'ios-simulator', '15.1', '26.5', '-syslibroot', sdk, '-undefined', 'error', '-twolevel_namespace',
                            axsw_obj, '-o', axsw_bin, '-lSystem', '-lobjc', '-framework', 'Foundation', '-framework', 'CoreFoundation'])
                axsw_dest = Path(prefix) / 'bin/FrostlineAXSystemWide'
                install_provider('ax_systemwide', axsw_bin, axsw_dest); axsw_dest.chmod(0o755)
                if env.get('LINUX_DISPLAY_SB_ALERT_AX') == '1':   # lab 2 t119: the SpringBoard helper is the same program
                    sb_dest = Path(prefix) / 'bin/FrostlineSpringBoard'
                    install_provider('ax_systemwide', axsw_dest, sb_dest); sb_dest.chmod(0o755)
                    files['bin/FrostlineSpringBoard'] = sha(sb_dest)
                files['bin/FrostlineAXSystemWide'] = sha(axsw_dest)
                record['ax_systemwide_server']['source_sha256'] = sha(axsw_source)
            if args.lsd_register_app:
                # lab 2 L2-LS-0015: the installer's half of LaunchServices registration (installd registers what it installs): the
                # app bundle, at the path it runs from, is registered with the hosted lsd by a provider helper whose entitlements are
                # its own __TEXT,__entitlements section (what lsd checks through csops). Spawned by DisplayHost with the jobs.
                assert 'com.apple.lsd' in args.launchd_job, '--lsd-register-app needs the hosted lsd'
                lr_source = SRC / 'linux-ls-register/ls_register.m'; lr_ents = SRC / 'linux-ls-register/ls_register.entitlements'
                lr_obj = run / 'ls_register.o'; lr_exe = run / 'frostline-lsregister'
                command('ls-register-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                        '-isysroot', sdk, '-fobjc-arc', '-fblocks', '-O0', '-g', '-Wall', '-c', lr_source, '-o', lr_obj])
                lr_extra = []
                if args.daemon_logs and 'lsregister' in args.daemon_logs.split(','):   # lab 2 C53 DIAGNOSTIC: LaunchServices' own os_log lines
                    lr_dh = run / 'ls_register_diag.o'
                    command('ls-register-diag-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator', '-isysroot', sdk,
                            '-fobjc-arc', '-fblocks', '-O0', '-g', '-DFL_MIN_TYPE=0', '-DFL_ENABLE_ALL_IMAGES', '-c', SRC / 'app-runner/diag_hooks.m', '-o', lr_dh])
                    lr_extra = [lr_dh]
                command('ls-register-link', [lane_root/lane['ld'], '-arch', 'arm64', '-platform_version', 'ios-simulator', '15.1', '26.5',
                        '-syslibroot', sdk, '-undefined', 'error', '-twolevel_namespace', '-sectcreate', '__TEXT', '__entitlements', lr_ents,
                        lr_obj] + lr_extra + ['-o', lr_exe, '-lSystem', '-lobjc', '-framework', 'Foundation'])
                lr_dest = Path(prefix) / 'bin/frostline-lsregister'
                shutil.copyfile(lr_exe, lr_dest); os.chmod(lr_dest, 0o755)
                files['bin/frostline-lsregister'] = sha(lr_dest)
                guest_app = '/Volumes/SystemRoot' + str(app)
                assert not set(guest_app) & set(':|'), guest_app
                # lab 2 C158: xcodebuild installs the UI-test target app next to the runner, so LaunchServices knows it. Without it
                # UserNotificationsServer's client check (LSBundleProxy for BSBundleIDForPID) fails and the app's remote
                # notification registration ends in didFailToRegisterForRemoteNotificationsWithError: nil (Wikipedia SIGSEGV in
                # swift_getErrorValue, MEASURED t57). FROSTLINE_UITEST_REGISTER_TARGET=0 = runner only.
                lsreg_bundles = [guest_app]
                ut_rec = record.get('uitest_target_job') or {}
                if ut_rec.get('program') and fl_switch('FROSTLINE_UITEST_REGISTER_TARGET') != '0':
                    ut_app = '/Volumes/SystemRoot' + str(Path(ut_rec['program']).parent)
                    assert not set(ut_app) & set(':|'), ut_app
                    if ut_app != guest_app:
                        lsreg_bundles.append(ut_app)
                env['LINUX_DISPLAY_DAEMONS'] = ':'.join([x for x in [env.get('LINUX_DISPLAY_DAEMONS', '')] if x] +
                                                        ['/%s|=|lsregister|%s%s' % (lr_dest, '|'.join(lsreg_bundles),
                                                         ('|--ls-probe' if args.daemon_logs and 'lsprobe' in args.daemon_logs.split(',') else '') +
                                                         ('|--register-error' if args.daemon_logs and 'lsregister' in args.daemon_logs.split(',') else '') +
                                                         ('|--diag-stall' if args.daemon_logs and 'lsstall' in args.daemon_logs.split(',') else ''))])   # lab 2 C57 DIAG (logs.lsstall)   # lab 2 C26/C53 (diagnostic)
                # lab 2 C57 seed: a launch that seeds the LaunchServices store (first scan of this runtime) waits up to 120 s for the registration
                env['LINUX_DISPLAY_WAIT_READY'] = '/frames/lsregister.ready:%d' % (120 if record.get('lsd_system_store', {}).get('source') == 'seed' else 30) + ':lsregister'   # lab 2 L2-LS-0024: install before launch; lab 2 C57: retried once
                record['lsd_register_app'] = {'source_sha256': sha(lr_source), 'entitlements_sha256': sha(lr_ents), 'bundle': guest_app,
                    'bundles': lsreg_bundles,
                    'output': ['frames/lsregister.stderr'], 'role': 'installer registration (installd registers what it installs)'}
                # lab 2 C58: the kept store already has this app: no helper, no wait (the helper's diagnostic options still need it)
                if (record.get('lsd_app_store') or {}).get('source') == 'cache' and len(lsreg_bundles) == 1 \
                        and not (args.daemon_logs and {'lsprobe', 'lsregister', 'lsstall'} & set(args.daemon_logs.split(','))):
                    record['lsd_app_store']['skip_registration'] = True
                    record['lsd_register_app']['skipped'] = 'registered in the kept store (lab 2 C58)'
                    # lab 2 C73: C54 starts both container managers at arming because the registration's wait on lsd's boot ran
                    # through them. With no registration, lsd boots during the launch only if the app itself asks LaunchServices
                    # (sharingd and lsd are demand jobs): Simplenote never does, and the two daemons only competed with it for CPU
                    # (first UI 8.5-9.0 s with them, 7.7-7.8 s without, MEASURED lab 2 t27); NetNewsWire and Ice Cubes do, and
                    # without them lsd's boot ran the container chain one after another again (Ice Cubes 11.1/12.6 s vs 10.0/10.4).
                    # So they start with lsd instead: companions of the lsd job (C50), in parallel with its boot, whenever it runs.
                    pw_all = [x for x in env.get('LINUX_DISPLAY_JOB_PREWARM', '').split(',') if x]
                    cm = [x for x in pw_all if x.split('@')[0] in ('containermanagerd', 'containermanagerd_system')]
                    lsd_tag = (record.get('launchd_jobs', {}).get('com.apple.lsd') or {}).get('tag')
                    if cm and lsd_tag:
                        rest = [x for x in pw_all if x not in cm]
                        if rest:
                            env['LINUX_DISPLAY_JOB_PREWARM'] = ','.join(rest)
                        else:
                            env.pop('LINUX_DISPLAY_JOB_PREWARM')
                        env['LINUX_DISPLAY_JOB_COMPANIONS'] = ','.join(x for x in [env.get('LINUX_DISPLAY_JOB_COMPANIONS')] +
                                                                       ['%s=%s' % (lsd_tag, x.split('@')[0]) for x in cm] if x)
                        record['launchd_job_prewarm']['with_lsd'] = {'companions': [x.split('@')[0] for x in cm],
                            'rule': 'registration skipped: the container managers start with lsd, not at arming (lab 2 C73)'}
                    if not args.device_host:   # the device host drops them per generation (device_requests)
                        env['LINUX_DISPLAY_DAEMONS'] = ':'.join(e for e in env['LINUX_DISPLAY_DAEMONS'].split(':')
                                                                if (e.split('|') + ['', '', ''])[2] != 'lsregister')
                        env.pop('LINUX_DISPLAY_WAIT_READY', None)
                # lab 2 C73: early children (L4-0056) hold every job's bootstrap requests until DisplayHost has started, but
                # DisplayHost waits for the registration helper (LINUX_DISPLAY_WAIT_READY) inside its start: the helper's requests
                # were held, both 30 s waits ran out, and a held request whose caller had gone away ended DisplayHost
                # (bootstrap-reply-context; MEASURED lab 2 t27 cp-svc: app exited before first UI, 7 of 7). A launch that
                # registers keeps the late child order; a launch from the kept store (C58, the common case) stays early.
                if env.get('LINUX_DISPLAY_WAIT_READY') and env.pop('LINUX_DISPLAY_EARLY_CHILDREN', None):
                    record.setdefault('early_children', {})['dropped'] = 'registration wait (lab 2 C73)'
            if args.simulated_location and 'com.apple.locationd' in args.launchd_job:
                # lab 2 C50: the simulator's simulated location. locationd's simulated provider is fed by CLSimulationManager (the
                # client of its com.apple.locationd.simulation service), as CoreSimulator feeds a simulator's locationd. The helper
                # is demand-armed with no names and started by DisplayHost each time locationd is spawned (companion rule), so an
                # app that never asks for location starts neither.
                m = re.fullmatch(r'(-?[0-9]{1,2}(?:\.[0-9]{1,8})?),(-?[0-9]{1,3}(?:\.[0-9]{1,8})?)', args.simulated_location)
                assert m and abs(float(m.group(1))) <= 90 and abs(float(m.group(2))) <= 180, args.simulated_location
                lsim_source = SRC / 'linux-location-sim/location_sim.m'; lsim_obj = run / 'location_sim.o'; lsim_exe = run / 'frostline-locationsim'
                if 'location_sim' not in overlay_paths:
                    command('location-sim-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                            '-isysroot', sdk, '-fobjc-arc', '-fblocks', '-O0', '-g', '-Wall', '-c', lsim_source, '-o', lsim_obj])
                    command('location-sim-link', [lane_root/lane['ld'], '-arch', 'arm64', '-platform_version', 'ios-simulator', '15.1', '26.5',
                            '-syslibroot', sdk, '-undefined', 'error', '-twolevel_namespace',
                            lsim_obj, '-o', lsim_exe, '-lSystem', '-lobjc', '-framework', 'Foundation'])
                lsim_dest = Path(prefix) / 'bin/frostline-locationsim'
                install_provider('location_sim', lsim_exe, lsim_dest); os.chmod(lsim_dest, 0o755)
                files['bin/frostline-locationsim'] = sha(lsim_dest)
                loc_tag = record['launchd_jobs']['com.apple.locationd']['tag']
                env['LINUX_DISPLAY_DAEMONS'] = ':'.join(['/%s|=|locationsim|%s|%s' % (lsim_dest, m.group(1), m.group(2))] +
                                                        [x for x in [env.get('LINUX_DISPLAY_DAEMONS', '')] if x])
                env['LINUX_DISPLAY_JOB_DEMAND_TAGS'] = ','.join([x for x in [env.get('LINUX_DISPLAY_JOB_DEMAND_TAGS', '')] if x] + ['locationsim'])
                env['LINUX_DISPLAY_JOB_COMPANIONS'] = ','.join(x for x in [env.get('LINUX_DISPLAY_JOB_COMPANIONS'), '%s=locationsim' % loc_tag] if x)
                record['simulated_location'] = {'source_sha256': sha(lsim_source), 'latitude': float(m.group(1)), 'longitude': float(m.group(2)),
                    'helper': '/bin/frostline-locationsim', 'companion_of': loc_tag, 'output': ['frames/locationsim.stderr', 'frames/locationsim.ready'],
                    'mechanism': 'CoreLocation CLSimulationManager -> locationd com.apple.locationd.simulation (as CoreSimulator)'}
            if args.bluetooth_service:   # steal-shims: bluetoothd's LE service for CoreBluetooth, a demand job (runtime/linux-bluetooth)
                bt_source, bt_obj, bt_exe, bt_dest = SRC / 'linux-bluetooth/bluetooth_sim.m', run / 'bluetooth_sim.o', run / 'FrostlineBluetooth', Path(prefix) / 'bin/FrostlineBluetooth'
                if 'bluetooth_sim' not in overlay_paths:
                    command('bluetooth-sim-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator', '-isysroot', sdk, '-fobjc-arc', '-fblocks', '-O2', '-Wall', '-Wextra', '-c', bt_source, '-o', bt_obj])
                    command('bluetooth-sim-link', [lane_root/lane['ld'], '-execute', '-arch', 'arm64', '-platform_version', 'ios-simulator', '15.1', '26.5', '-syslibroot', sdk, '-undefined', 'error', '-twolevel_namespace', bt_obj, '-o', bt_exe, '-lSystem', '-lobjc', '-framework', 'Foundation', '-framework', 'CoreFoundation'])
                install_provider('bluetooth_sim', bt_exe, bt_dest); bt_dest.chmod(0o755); files['bin/FrostlineBluetooth'] = sha(bt_dest)
                env['LINUX_DISPLAY_DAEMONS'] = ':'.join([x for x in [env.get('LINUX_DISPLAY_DAEMONS', '')] if x] + ['/%s|=com.apple.server.bluetooth.le.att.xpc|frostlinebluetooth' % bt_dest])
                env['LINUX_DISPLAY_JOB_DEMAND_TAGS'] = ','.join([x for x in [env.get('LINUX_DISPLAY_JOB_DEMAND_TAGS', '')] if x] + ['frostlinebluetooth'])
                record['bluetooth_service'] = {'source_sha256': sha(bt_source), 'program': '/bin/FrostlineBluetooth', 'services': ['com.apple.server.bluetooth.le.att.xpc'], 'start': 'demand', 'radio': '/frames/bluetooth-radio', 'answer': '/frames/bluetooth-status', 'output': ['frames/frostlinebluetooth.stderr']}
            if {'com.apple.assetsd', 'com.apple.contactsd'} & set(args.launchd_job):   # device media add: the import helper (runtime/linux-media-import), entitled only to tcc.allow Photos + AddressBook, a demand job with no names that only DisplayHost's media follower starts
                mi_src, mi_obj, mi_exe, mi_dest = SRC / 'linux-media-import', run / 'media_import.o', run / 'frostline-mediaimport', Path(prefix) / 'bin/frostline-mediaimport'
                command('media-import-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator', '-isysroot', sdk, '-fobjc-arc', '-fblocks', '-O1', '-Wall', '-c', mi_src / 'media_import.m', '-o', mi_obj])
                command('media-import-link', [lane_root/lane['ld'], '-arch', 'arm64', '-platform_version', 'ios-simulator', '15.1', '26.5', '-syslibroot', sdk, '-undefined', 'error', '-twolevel_namespace', '-sectcreate', '__TEXT', '__entitlements',
                        mi_src / 'media_import.entitlements', mi_obj, '-o', mi_exe, '-lSystem', '-lobjc', '-framework', 'Foundation', '-framework', 'Photos', '-framework', 'Contacts'])
                shutil.copyfile(mi_exe, mi_dest); os.chmod(mi_dest, 0o755); files['bin/frostline-mediaimport'] = sha(mi_dest)
                env['LINUX_DISPLAY_DAEMONS'] = ':'.join([x for x in [env.get('LINUX_DISPLAY_DAEMONS', '')] if x] + ['/%s|=|mediaimport' % mi_dest])
                env['LINUX_DISPLAY_JOB_DEMAND_TAGS'] = ','.join([x for x in [env.get('LINUX_DISPLAY_JOB_DEMAND_TAGS', '')] if x] + ['mediaimport'])
            if args.extensionkit_service or args.framework_xpc_service or args.view_services:   # lab 2 C95: extension jobs use it too
                # lab 2 C17: the XPC-service role library for hosted framework XPC services (Foundation + libxpc only).
                xs_source = SRC / 'linux-xpc-service/xpc_service_role.m'
                # An app's extension and Apple's hosted services load this library and no observer: APP_CODE_PIECES
                xa_objs = app_code_objects('service', 'xpc_service_role', '/bin/FrostlineXPCServiceRole.dylib', APP_CODE_PIECES)
                provider_dylib('xpc_service_role', xs_source, 'FrostlineXPCServiceRole.dylib', ['-fobjc-arc', '-fblocks', '-O0', '-g'], ['-lobjc', '-framework', 'Foundation'], xa_objs)
                if args.extensionkit_service: record['extensionkit_service']['role_source_sha256'] = sha(xs_source)
                for xr in record.get('framework_xpc_services', []): xr['role_source_sha256'] = sha(xs_source)
            # canon4.25 r4: opt-in (variant hostedtree, or FROSTLINE_HOSTED_TREE=1). On by default it dropped characters typed into
            # SafariViewService's sign-in field: Ice Cubes 23/27 and 26/27, Mastodon 22/27 (MEASURED c425r3b-sb7/sb8 first tries,
            # every r1/r2 run passed that step). lab 2 C99: nothing was dropped (the field check judged a web field WebKit was
            # still filling); the stack passes FROSTLINE_HOSTED_TREE=1 by default again (launch.py, nohostedtree = off).
            hosted_tree_on = (args.view_services or env.get('LINUX_DISPLAY_UITEST_APP_SCENE') == '1') and fl_switch('FROSTLINE_HOSTED_TREE', '0') == '1'
            # lab 2 C174: Liquid Glass in view services (the document picker's tab bar): the app's glass hinter, built for a view
            # service (no connected scene; hints in its own file, which DisplayHost merges), in the same insert as the hosted tree,
            # with or without the tree. MEASURED t64: without it the picker's Recents / Shared / Browse tabs were not drawn (the
            # scoreboard's drawn rule refused Browse; KeePassium / Pocket Casts stopped before On My iPhone).
            # FROSTLINE_HOSTED_GLASS=0 = off (the insert is then as before).
            hosted_glass_on = bool(args.view_services) and fl_switch('FROSTLINE_HOSTED_GLASS', '1') == '1'
            # lab 2 t122: and in a UI test, for its app under test (launcher.c gives it the glass token; FROSTLINE_UITEST_GLASS=0 = off)
            if not hosted_glass_on and fl_switch('FROSTLINE_HOSTED_GLASS', '1') == '1' and \
                    (record.get('uitest_target_job') or {}).get('tag') == 'uitarget' and fl_switch('FROSTLINE_UITEST_GLASS') != '0':
                hosted_glass_on = True
            if hosted_tree_on or hosted_glass_on:
                # lab 2 C96 (W4-16): the text/tree channel in every hosted view-service job (sheets a view service draws above the
                # app), per pid; the CLI merges those trees into ui-tree. FROSTLINE_HOSTED_TREE=0 = off.
                ht_source = SRC / 'app-runner/text_input.m'; ht_obj = run / 'hosted_tree.o'; ht_lib = run / 'FrostlineHostedTree.dylib'
                # The app under a UI test and Apple's view services load this library and no observer: both lists of pieces. First in the link:
                # text_input.m starts a thread while the library loads, and the entry of os_log_create is written before anything else can
                # call it (entry_patch.h).
                ht_objs, ht_fw = app_code_objects('hosted', 'hosted_tree', '/bin/FrostlineHostedTree.dylib', APP_CODE_PIECES | APP_SCREEN_PIECES), []
                if hosted_tree_on:
                    if 'hosted_tree' not in overlay_paths:
                        command('hosted-tree-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                                '-isysroot', sdk, '-fobjc-arc', '-fblocks', '-O0', '-g', '-Wall', '-Wextra', '-DFROSTLINE_HOSTED_TREE=1',
                                '-include', FL_DIR_WATCH_H, '-c', ht_source, '-o', ht_obj])
                    ht_objs.append(ht_obj)
                if hosted_glass_on:   # lab 2 C174
                    hg_source = SRC / 'linux-ui-observer/glass/glass_hint.m'; hg_obj = run / 'hosted_glass.o'
                    if 'hosted_tree' not in overlay_paths:
                        command('hosted-glass-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                                '-isysroot', sdk, '-fobjc-arc', '-fblocks', '-O0', '-g', '-Wall', '-Wextra', '-DFROSTLINE_GLASS_HINT_HOSTED=1',
                                '-c', hg_source, '-o', hg_obj])
                    ht_objs.append(hg_obj); ht_fw = ['-framework', 'QuartzCore']
                    record['hosted_glass'] = {'source_sha256': sha(hg_source), 'hints': '/Users/runner/tmp/frostline-glass-hints-vs-<pid>.txt'}
                # lab 2 C176: the menu passthrough gate (linux-ui-observer/passthrough_gate.m) in the same insert: view services and a
                # UI test's app under test (the top-level UIKitApplication job) get FrostlineHostedTree.dylib, not LinuxUIObserver.dylib.
                # MEASURED t66: without it Menu62's test01 tap over the search field still focused the field under the open menu.
                if fl_switch('FROSTLINE_PASSTHROUGH_GATE', '1') != '0':
                    hp_source = SRC / 'linux-ui-observer/passthrough_gate.m'; hp_obj = run / 'hosted_passthrough.o'
                    if 'hosted_tree' not in overlay_paths:
                        command('hosted-passthrough-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                                '-isysroot', sdk, '-fobjc-arc', '-fblocks', '-O2', '-g', '-Wall', '-Wextra', '-Wno-unused-parameter',
                                '-c', hp_source, '-o', hp_obj])
                    ht_objs.append(hp_obj)
                    record['hosted_passthrough_gate'] = {'source_sha256': sha(hp_source), 'embedded_in': '/bin/FrostlineHostedTree.dylib'}
                # lab 2 C179: the main run loop reaches BeforeWaiting at least every 16 ms while busy (runloop_fairness.m), here too:
                # a UI test's app under test and view services get FrostlineHostedTree.dylib, not LinuxUIObserver.dylib.
                # canon4.37.2: always linked. The object reads FROSTLINE_RUNLOOP_FAIRNESS=0 itself when it loads; leaving it out
                # of the link gave a link form no kit records, so the off switch failed every installed launch (4.36-4.37.1:
                # "hosted-tree-link: no prebuilt entry").
                hr_source = SRC / 'linux-ui-observer/runloop_fairness.m'; hr_obj = run / 'hosted_runloop_fairness.o'
                if 'hosted_tree' not in overlay_paths:
                    command('hosted-runloop-fairness-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                            '-isysroot', sdk, '-fobjc-arc', '-fblocks', '-O2', '-g', '-Wall', '-Wextra', '-Wno-unused-parameter',
                            '-include', hr_source.parent / 'fl_runloop_fairness_gate.h', '-c', hr_source, '-o', hr_obj])
                ht_objs.append(hr_obj)
                record['hosted_runloop_fairness'] = {'source_sha256': sha(hr_source), 'embedded_in': '/bin/FrostlineHostedTree.dylib',
                                                     'kill_switch': 'FROSTLINE_RUNLOOP_FAIRNESS=0 (read by the object at load)'}
                if 'hosted_tree' not in overlay_paths:
                    command('hosted-tree-link', [lane_root/lane['ld'], '-dylib', '-arch', 'arm64', '-platform_version',
                            'ios-simulator', '15.1', '26.5', '-syslibroot', sdk, '-undefined', 'error', '-twolevel_namespace',
                            '-install_name', '/bin/FrostlineHostedTree.dylib', *ht_objs, '-o', ht_lib, '-lSystem', '-lobjc',
                            '-framework', 'Foundation', '-framework', 'UIKit', '-framework', 'CoreGraphics', *ht_fw])
                ht_dest = Path(prefix) / 'bin/FrostlineHostedTree.dylib'
                install_provider('hosted_tree', ht_lib, ht_dest)
                files['bin/FrostlineHostedTree.dylib'] = sha(ht_dest)
                env['LINUX_DISPLAY_VIEW_SERVICE_TREE'] = '/bin/FrostlineHostedTree.dylib'
                if hosted_tree_on:
                    record['hosted_tree'] = {'source_sha256': sha(ht_source), 'insert': '/bin/FrostlineHostedTree.dylib (view-service and opted-in UIKitApplication jobs)',
                                             'channel': '/frames/frostline-hosted-<pid>-text-cmd-<n>.txt'}
            if args.extension_registry and daemons:
                # lab 2 L2-SS-0010: the same registry, Foundation-only, inserted by DisplayHost into its daemons (the genuine sharingd
                # asks ExtensionKit itself; its constructor is gated by LINUX_UI_OBSERVER_EXTENSION_REGISTRY, which daemons inherit).
                xr_source = SRC / 'linux-ui-observer/extension_registry.m'; xr_obj = run / 'extension_registry_daemon.o'
                xr_lib = run / 'LinuxExtRegistry.dylib'
                if 'extension_registry_daemon' not in overlay_paths:
                    command('ext-registry-daemon-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                            '-isysroot', sdk, '-fobjc-arc', '-fblocks', '-O0', '-g', '-Wall', '-Wextra', '-c', xr_source, '-o', xr_obj])
                    command('ext-registry-daemon-link', [lane_root/lane['ld'], '-dylib', '-arch', 'arm64', '-platform_version',
                            'ios-simulator', '15.1', '26.5', '-syslibroot', sdk, '-undefined', 'error', '-twolevel_namespace',
                            '-install_name', '/bin/LinuxExtRegistry.dylib', xr_obj, '-o', xr_lib, '-lSystem', '-lobjc', '-framework', 'Foundation'])
                xr_dest = Path(prefix) / 'bin/LinuxExtRegistry.dylib'
                install_provider('extension_registry_daemon', xr_lib, xr_dest)
                files['bin/LinuxExtRegistry.dylib'] = sha(xr_dest)
                env['LINUX_DISPLAY_DAEMON_EXT_REGISTRY'] = '/bin/LinuxExtRegistry.dylib'
                env['LINUX_UI_OBSERVER_EXTENSION_REGISTRY'] = '1'
                record['extension_registry_daemons'] = {'source_sha256': sha(xr_source), 'dylib': '/bin/LinuxExtRegistry.dylib',
                    'scope': 'provider-spawned daemons (LINUX_DISPLAY_DAEMONS)', 'label': 'STOPGAP with the in-app registry'}
            if args.ui_observer:
                observer_overlay = overlay_paths.get('ui_observer')

                def observer_command(name, argv):
                    if observer_overlay is None:
                        command(name, argv)

                source = SRC / 'app-runner/ui_observer.m'
                obj = run / 'ui_observer.o'
                observer_command('observer-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                        '-isysroot', sdk, '-fobjc-arc', '-fblocks', '-O0', '-g', '-Wall', '-Wextra',
                        '-c', source, '-o', obj])
                observer_objects = []
                if args.rnskia_include is not None:
                    # The Skia view module has no Metal device here: rasterize its SkPictures on the CPU on one render pthread.
                    skia_source = SRC / 'app-runner/skia_raster_bg.mm'
                    skia_obj = run / 'skia_raster.o'
                    observer_command('skia-raster-compile', [lane_root/lane['clang'], '-x', 'objective-c++', '-std=c++17', '-stdlib=libc++',
                            '-target', 'arm64-apple-ios15.1-simulator', '-I', args.rnskia_include.parent.parent, '-I', args.rnskia_include,
                            '-DSK_RELEASE', '-DNDEBUG', '-DFROSTLINE_SKIA_DEFAULT_SCALE=0.35',  # canon4.4 (lab 3 0153): parity-gated 0.35
                            '-isysroot', sdk, '-fobjc-arc', '-fblocks', '-O2', '-g', '-Wall', '-Wextra',
                            '-c', skia_source, '-o', skia_obj])
                else:
                    skia_source = SRC / 'app-runner/skia_fallback.m'
                    skia_obj = run / 'skia_fallback.o'
                    observer_command('skia-fallback-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                            '-isysroot', sdk, '-fobjc-arc', '-fblocks', '-O0', '-g', '-Wall', '-Wextra',
                            '-c', skia_source, '-o', skia_obj])
                input_source = SRC / 'app-runner/input_observer.m'
                input_obj = run / 'input_observer.o'
                observer_command('input-observer-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                        '-isysroot', sdk, '-fobjc-arc', '-fblocks', '-O0', '-g', '-Wall', '-Wextra',
                        '-c', input_source, '-o', input_obj])
                hid_receipts_source = SRC / 'app-runner/hid_receipts.m'
                hid_receipts_obj = run / 'hid_receipts.o'
                observer_command('hid-receipts-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                        '-isysroot', sdk, '-fobjc-arc', '-fblocks', '-O0', '-g', '-Wall', '-Wextra',
                        '-c', hid_receipts_source, '-o', hid_receipts_obj])
                observer_objects += [skia_obj, input_obj, hid_receipts_obj]
                observer_objects.extend(compile_glass_observers(args, config, observer_command, lane_root / lane['clang'],
                                                               sdk, run, Path(prefix), record))
                text_input_source = SRC / 'app-runner/text_input.m'
                text_input_obj = run / 'text_input.o'
                observer_command('text-input-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                        '-isysroot', sdk, '-fobjc-arc', '-fblocks', '-O0', '-g', '-Wall', '-Wextra', '-include', FL_DIR_WATCH_H,
                        '-c', text_input_source, '-o', text_input_obj])
                # canon4.7 (P72): doctor hooks (os_log error/fault mirror, abort site, dlopen/dlsym failures).
                diag_source = SRC / 'app-runner/diag_hooks.m'
                diag_obj = run / 'diag_hooks.o'
                observer_command('diag-hooks-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                        '-isysroot', sdk, '-fobjc-arc', '-fblocks', '-O0', '-g', '-Wall', '-Wextra',
                        '-c', diag_source, '-o', diag_obj])
                observer_objects.append(diag_obj)
                # lab 2 C52: gradient interpolation spaces for the software compositor (SwiftUI gradients); STOPGAP, opt-out
                # FROSTLINE_GRADIENT_SPACE=0 or /Users/runner/tmp/frostline-gradient-space-off.
                def observer_o2(step, name, *extra):   # a linux-ui-observer source at -O2 with the shared flags, linked into the observer
                    src, obj = SRC / 'linux-ui-observer' / name, run / (Path(name).stem + '.o')
                    observer_command(step, [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator', '-isysroot', sdk, '-fobjc-arc',
                                            '-fblocks', '-O2', '-g', '-Wall', '-Wextra', '-Wno-unused-parameter', *extra, '-c', src, '-o', obj])
                    observer_objects.append(obj)
                    return src
                gs_source = observer_o2('gradient-space-compile', 'gradient_space.m')
                # steal-shims: CoreMotion's sensors in apps not Apple's (a port of x86Sim's simmotion.m), fed by frostline device motion
                record['motion_sim'] = {'source_sha256': sha(observer_o2('motion-sim-compile', 'motion_sim.m')), 'embedded_in': '/bin/LinuxUIObserver.dylib',
                    'sample_sha256': sha(SRC / 'linux-ui-observer/fl_motion_sample.h'), 'command': 'sensor-motion set|rest|status'}
                # steal-shims: the camera in apps not Apple's (a port of x86Sim's simcam.m), dlopened by the observer at frostline device camera
                provider_dylib('camera_sim', SRC / 'linux-camera/camera_sim.m', 'FrostlineCamera.dylib', ['-fobjc-arc', '-fblocks', '-O2'], ['-lobjc', *[w for f in ('Foundation', 'CoreFoundation', 'CoreGraphics', 'CoreMedia', 'CoreVideo', 'CoreImage', 'IOSurface', 'QuartzCore', 'ImageIO', 'VideoToolbox') for w in ('-framework', f)]])
                record['camera_sim'] = {'source_sha256': sha(SRC / 'linux-camera/camera_sim.m'), 'dylib_sha256': files['bin/FrostlineCamera.dylib'], 'command': 'sensor-camera set|off|status'}
                # lab 2 C176: a tap outside an open menu only dismisses it (the passthrough gate's Ended state is applied before the
                # menu's teardown removes the gate); FROSTLINE_PASSTHROUGH_GATE=0 in the app child = off.
                pg_source = observer_o2('passthrough-gate-compile', 'passthrough_gate.m')
                record['passthrough_gate'] = {'source_sha256': sha(pg_source), 'embedded_in': '/bin/LinuxUIObserver.dylib',
                    'kill_switch': 'FROSTLINE_PASSTHROUGH_GATE=0 (app child)',
                    'mechanism': '-[_UIPassthroughScrollInteraction _tearDown]: when its gate reads Ended (not yet applied), UIKit\'s '
                                 '-[UIGestureEnvironment _forceUpdateForSpringBoardOnly] (objc_direct; 23F77 LC_UUID + 32 entry bytes '
                                 'checked) runs first, so the gate cancels the delayed touch as the BeforeWaiting update would'}
                # lab 2 C179: on a polling turn of the main run loop with no BeforeWaiting for FROSTLINE_RUNLOOP_FAIRNESS_MS (16 ms),
                # CoreFoundation's own __CFRunLoopDoObservers(BeforeWaiting) runs there (one branch in __CFRunLoopRun, 23F77 LC_UUID and
                # site bytes checked). UIKit's idle actions, gesture updates and autorelease pops no longer wait for a quiet turn.
                # FROSTLINE_RUNLOOP_FAIRNESS=0 in the app child = off.
                rf_source = observer_o2('runloop-fairness-compile', 'runloop_fairness.m', '-include', SRC / 'linux-ui-observer/fl_runloop_fairness_gate.h')
                record['runloop_fairness'] = {'source_sha256': sha(rf_source), 'embedded_in': '/bin/LinuxUIObserver.dylib',
                    'kill_switch': 'FROSTLINE_RUNLOOP_FAIRNESS=0 (app child); FROSTLINE_RUNLOOP_FAIRNESS_MS (default 16)',
                    'mechanism': '__CFRunLoopRun+0x344 (CoreFoundation 23F77 LC_UUID + 24 site bytes checked): on a polling turn of the '
                                 'main run loop with no BeforeWaiting for the threshold and no main-queue work waiting (or 500 ms of '
                                 'waiting), __CFRunLoopDoObservers(BeforeWaiting) runs, then the turn polls as before'}
                # lab 3 v59 L3-0326: a CIContext that CoreImage cannot back with a GPU (no Metal device for CoreImage, no EAGL)
                # renders on CoreImage's own CPU renderer instead of being nil; FROSTLINE_CI_CPU_FALLBACK=0 = off.
                ci_source = observer_o2('ci-context-compile', 'ci_context.m')
                record['ci_context'] = {'source_sha256': sha(ci_source), 'embedded_in': '/bin/LinuxUIObserver.dylib',
                    'env': 'FROSTLINE_CI_CPU_FALLBACK=0 (off), FROSTLINE_CI_INDIUM_GPU=1 (keep Indium device contexts)',
                    'mechanism': '-[CIContext initWithOptions:] answers +[CIContext internalSWContextWithOptions:] (CoreImage\'s CPU '
                                 'renderer) when the genuine init returns nil; Indium-device contexts likewise'}
                # lab 3 v59 L3-0327: GLES textures above the software renderer's GL_MAX_TEXTURE_SIZE (4096) are stored reduced
                # instead of failing (SpriteKit/GLKit on the simulator's GLES); FROSTLINE_GL_TEXLIMIT=0 = off.
                gl_source = observer_o2('gl-texture-limit-compile', 'gl_texture_limit.m', '-Wno-deprecated-declarations')
                record['gl_texture_limit'] = {'source_sha256': sha(gl_source), 'embedded_in': '/bin/LinuxUIObserver.dylib',
                    'env': 'FROSTLINE_GL_TEXLIMIT=0 (off)',
                    'mechanism': 'glTexImage2D/glTexSubImage2D/glDeleteTextures symbol pointers rebound in every image; an upload '
                                 'above GL_MAX_TEXTURE_SIZE is box-filtered by an integer factor per axis until it fits'}
                # lab 2 t130 (#612 class runaway): a SwiftUI shadow/blur under a near-zero scale is not handed to RenderBox's CPU
                # renderer, whose mask for it is (radius/scale)^2 px (6-20 GB, OOM). FROSTLINE_RB_MIN_SCALE=0 in the app child = off.
                rg_source = observer_o2('rb-shadow-guard-compile', 'rb_shadow_guard.m')
                record['rb_shadow_guard'] = {'source_sha256': sha(rg_source), 'embedded_in': '/bin/LinuxUIObserver.dylib',
                    'env': 'FROSTLINE_RB_MIN_SCALE=0 (off; default 0.005), FROSTLINE_RBGUARD_VERBOSE=1',
                    'mechanism': 'SwiftUICore symbol pointers for RBDrawingStateAddShadowStyle{,2,3}/AddBlurFilter rebound to '
                                 'trampolines: the style is not added when the smaller singular value of RBDrawingStateGetCTM(state) '
                                 'is below the minimum scale (sub-pixel content)'}
                # lab 3 v67 L3-0365: a clipped GLES polygon whose clipper edge vertex rounds a few ulps outside the drawable is no
                # longer dropped whole by GLRendererFloat's polygon setup (SuperTuxKart's purple sky, AVAE's floor); window x/y of
                # vertices on a +-w clip plane are snapped to the integral viewport edge. FROSTLINE_GL_CLIP_EDGE=0 = off.
                ce_source = observer_o2('gl-clip-edge-compile', 'gl_clip_edge.m')
                record['gl_clip_edge'] = {'source_sha256': sha(ce_source), 'entry_patch_sha256': sha(SRC / 'linux-ui-observer/entry_patch.h'), 'embedded_in': '/bin/LinuxUIObserver.dylib',
                    'env': 'FROSTLINE_GL_CLIP_EDGE=0 (off); diagnostics: =hook (hook only, no snap), _STATS=1 (counters), '
                           '_CTL=<file> (snap/hook-only switched at run time for same-scene A/B)',
                    'mechanism': '23F77 GLEngine _gleClipPoly entry branch (LC_UUID + entry-byte SHA-256 checked, run-time trampoline); '
                                 'after the genuine clip, output vertices with clip x/y == +-w get window x/y rounded to the integer '
                                 'when within 1/64 px'}
                # While a viewer draws the scene and asks for it (`scene`, rows_ahead on its stdin), lists make their rows ahead of the glass, and the app hears of a row
                # when it is on the glass. With nobody asking every method is Apple's own.
                ra_source = observer_o2('rows-ahead-compile', 'rows_ahead.m')
                record['rows_ahead'] = {'source_sha256': sha(ra_source), 'lease_sha256': sha(SRC / 'arm-genuine-ca/scene_tap.h'), 'embedded_in': '/bin/LinuxUIObserver.dylib',
                    'command': 'scene, {"rows_ahead":POINTS} on stdin (/frames/scene.rows)',
                    'mechanism': '-[UICollectionView _visibleBounds] larger while _updateVisibleCellsNow: runs; the delegate and AppearanceEffect are told when a row touches the glass'}
                # The app's own requests and answers in the server's place, for `frostline net calls` and `net fake`. With nobody asking every method is Apple's own.
                nc_source = observer_o2('net-calls-compile', 'net_calls.m')
                record['net_calls'] = {'source_sha256': sha(nc_source), 'embedded_in': '/bin/LinuxUIObserver.dylib',
                    'command': 'net calls, net fake, net clear (/frames/frostline-net.json)',
                    'mechanism': 'the steps of CFNetwork\'s __NSCFLocalSessionTask (six methods, their types checked) are noted; a request that a fake names is '
                                 'loaded by a URL protocol of ours, offered to CFNetwork alone'}
                # Which functions use the CPU and what holds the main thread up, for `frostline device profile`. Nothing runs until somebody asks.
                cp_source = observer_o2('cpu-profile-compile', 'cpu_profile.m')
                record['cpu_profile'] = {'source_sha256': sha(cp_source), 'time_sha256': sha(SRC / 'linux-ui-observer/linux_time.h'), 'embedded_in': '/bin/LinuxUIObserver.dylib', 'command': 'device profile',
                    'mechanism': 'a thread of ours asks Linux which threads of the app run, stops each for microseconds and notes its callers'}
                # What the app has in memory and what nothing leads to any more, for `frostline device memory`. Nothing runs until somebody asks.
                am_source = observer_o2('app-memory-compile', 'app_memory.m')
                record['app_memory'] = {'source_sha256': sha(am_source), 'time_sha256': sha(SRC / 'linux-ui-observer/linux_time.h'), 'embedded_in': '/bin/LinuxUIObserver.dylib', 'command': 'device memory',
                    'mechanism': 'all threads stand still while the allocator lists its blocks and every number that could be a pointer is followed'}
                # An app's background task run on demand, for `frostline device background-task`. Nothing runs until somebody asks.
                bt_source = observer_o2('background-tasks-compile', 'background_tasks.m')
                record['background_tasks'] = {'source_sha256': sha(bt_source), 'time_sha256': sha(SRC / 'linux-ui-observer/linux_time.h'), 'embedded_in': '/bin/LinuxUIObserver.dylib',
                    'command': 'device background-task', 'mechanism': "the handler that the app registered with Apple's scheduler gets a task of Apple's class"}
                # The page in an app's web view, for `frostline device web`: a script run in it, and its console. Nothing runs until somebody asks.
                record['web_page'] = {'source_sha256': sha(observer_o2('web-page-compile', 'web_page.m')), 'embedded_in': '/bin/LinuxUIObserver.dylib', 'command': 'device web',
                    'mechanism': "WebKit's public callAsyncJavaScript in the page's own world"}
                # What the app let a person feel, for `frostline device haptics`. Nothing is touched until somebody asks.
                record['haptics'] = {'source_sha256': sha(observer_o2('haptics-compile', 'haptics.m')), 'embedded_in': '/bin/LinuxUIObserver.dylib', 'command': 'device haptics',
                    'mechanism': "one of ours before UIKit's public feedback methods and, in the app's own import tables, before AudioToolbox's vibration"}
                # What the app's variables hold at a line of its source, for `frostline device at`. Nothing is changed until somebody asks.
                record['line_look'] = {'source_sha256': sha(observer_o2('line-look-compile', 'line_look.m')), 'values_sha256': sha(observer_o2('swift-value-compile', 'swift_value.m')), 'embedded_in': '/bin/LinuxUIObserver.dylib', 'command': 'device at',
                    'mechanism': "the instruction at the line becomes a branch to ours, which reads the variables by Swift's own record of their types, does what it did and goes on"}
                # An app that keys a table by its OSLog objects: with the system log off Apple's library gives every category one shared
                # object. FROSTLINE_LOG_OBJECTS=0 = off.
                lo_source = observer_o2('log-objects-compile', 'log_objects.m')
                record['log_objects'] = {'source_sha256': sha(lo_source), 'table_sha256': sha(SRC / 'linux-ui-observer/fl_log_objects.h'),
                    'entry_patch_sha256': sha(SRC / 'linux-ui-observer/entry_patch.h'), 'embedded_in': '/bin/LinuxUIObserver.dylib',
                    'env': 'FROSTLINE_LOG_OBJECTS=0 (off)',
                    'mechanism': 'os_log_create entry branch (the exported symbol, its four entry instructions checked); an answer of '
                                 'OS_LOG_DISABLED becomes a copy of it, one for each subsystem and category'}
                # A look asks every element for its label, and Apple reads two files from the disk for each system symbol, every time. The answers
                # are kept for the life of the process. FROSTLINE_SYMBOL_NAMES=0 = off, =check compares every kept answer with Apple's.
                sn_source = observer_o2('symbol-names-compile', 'symbol_names.m')
                record['symbol_names'] = {'source_sha256': sha(sn_source), 'table_sha256': sha(SRC / 'linux-ui-observer/fl_symbol_names.h'),
                    'entry_patch_sha256': sha(SRC / 'linux-ui-observer/entry_patch.h'), 'embedded_in': '/bin/LinuxUIObserver.dylib',
                    'env': 'FROSTLINE_SYMBOL_NAMES=0 (off), check (compares)',
                    'mechanism': 'AXSSAccessibilityDescriptionForSymbolName entry branch (the exported symbol, its four entry instructions '
                                 'checked, written when dyld adds the image); one answer for each symbol and language'}
                # metal-batch-13: AVPlayer's video consumer stops its QoS ladder at non-droppable frames (I-frames only froze video
                # for good when in-app decoding fell behind). On by default (root 12-11, with #2242); FROSTLINE_VIDEO_QOS_GUARD=0 turns it off.
                vq_source = observer_o2('vmc-qos-guard-compile', 'vmc_qos_guard.m')
                record['vmc_qos_guard'] = {'source_sha256': sha(vq_source), 'guard_sha256': sha(SRC / 'linux-ui-observer/fl_vmc_qos_guard.h'),
                    'entry_patch_sha256': sha(SRC / 'linux-ui-observer/entry_patch.h'), 'embedded_in': '/bin/LinuxUIObserver.dylib',
                    'env': 'FROSTLINE_VIDEO_QOS_GUARD=0 (off; on by default)',
                    'mechanism': '23F77 MediaToolbox vmc2AdjustQualityOfService entry branch (LC_UUID + SHA-256 of the first 0x60 bytes '
                                 'checked, run-time trampoline); a step up at level 1 (non-droppable frames) or above returns at once'}
                record['iosurface_oneway'] = {'source_sha256': sha(observer_o2('iosurface-oneway-compile', 'iosurface_oneway.m')), 'ledger_sha256': sha(SRC / 'arm-display/iosurface_ledger.h'), 'entry_patch_sha256': sha(SRC / 'linux-ui-observer/entry_patch.h'), 'embedded_in': '/bin/LinuxUIObserver.dylib (+ FrostlineWebKitBridge for WebKit helpers)', 'env': 'FROSTLINE_IOSURFACE_ONEWAY=0 (off; on by default), _STATS=1; DisplayHost LINUX_DISPLAY_IOSURFACE_ONEWAY=0 = off for every app', 'mechanism': 'metal-batch-15: 23F77 IOSurface client Inc/Dec/IsInUse/SetBulkAttachments entry branches (LC_UUID + 16 entry bytes checked); own plain count, 15/16 sent one way, IsInUse = own || the read-only page the server gives holders'}
                record['question_icons_ask'] = {'source_sha256': sha(observer_o2('question-icons-compile', 'question_icons.m')), 'embedded_in': '/bin/LinuxUIObserver.dylib',
                    'env': 'FROSTLINE_DRAW_QUESTION_ICONS=1 (a quiet phone: launch.py)'}
                record['two_screens_keyboard'] = {'source_sha256': sha(observer_o2('two-screens-keyboard-compile', 'two_screens_keyboard.m')), 'embedded_in': '/bin/LinuxUIObserver.dylib',
                    'env': 'FROSTLINE_SCREENS (a phone with two screens); without it nothing of it runs'}
                record['gradient_space'] = {'source_sha256': sha(gs_source), 'embedded_in': '/bin/LinuxUIObserver.dylib',
                    'label': 'STOPGAP until the render server colour-matches gradient spaces',
                    'mechanism': '-[CAGradientLayer _copyRenderLayer:layerFlags:commitFlags:] answers colors/locations/colorSpace with '
                                 'the gradient pre-interpolated in its colorSpace and converted to extended sRGB (model layer untouched)'}
                record['diag_hooks'] = {'source_sha256': sha(diag_source), 'embedded_in': '/bin/LinuxUIObserver.dylib', 'enabled': True}
                addition_sources = observer_addition_sources(SRC)
                addition_objs = [run / ('observer-addition-%d.o' % i) for i in range(len(addition_sources))]
                for addition_source, addition_obj in zip(addition_sources, addition_objs):
                    observer_command('observer-addition-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                            '-isysroot', sdk, '-fobjc-arc', '-fobjc-arc-exceptions', '-fblocks', '-O0', '-g', '-Wall', '-Wextra',
                            '-c', addition_source, '-o', addition_obj])
                if args.app_group_containers:
                    ag_source = SRC / 'linux-ui-observer/app_groups.m'; ag_obj = run / 'app_groups.o'
                    command('app-groups-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                            '-isysroot', sdk, '-fobjc-arc', '-fblocks', '-O0', '-g', '-Wall', '-Wextra',
                            '-c', ag_source, '-o', ag_obj])
                    observer_objects.append(ag_obj)
                    record['app_group_containers'] = {'source_sha256': sha(ag_source), 'embedded_in': '/bin/LinuxUIObserver.dylib',
                        'mechanism': 'dyld interpose of container_create_or_lookup_app_group_path_by_app_group_identifier: '
                                     '$HOME/Library/Group Containers/<id> (no containermanagerd)'}
                    if (record.get('uitest_target_job') or {}).get('tag') == 'uitarget' and fl_switch('FROSTLINE_UITARGET_APP_GROUPS') != '0':
                        # lab 2 t151: and in the UI test's app under test (the uitarget job, launcher.c), which runs no observer. MEASURED
                        # lab 2/lab 4: Wikipedia (NSURL nil path in -[MWKDataStore initWithContainerURL:], SIGABRT) and NetNewsWire
                        # (SIGTRAP, force-unwrapped group container) died ~1 s into every XCUITest launch: zero harness steps on every board
                        agl = run / 'FrostlineAppGroups.dylib'
                        command('app-groups-link', [lane_root/lane['ld'], '-dylib', '-arch', 'arm64', '-platform_version',
                                'ios-simulator', '15.1', '26.5', '-syslibroot', sdk, '-undefined', 'error', '-twolevel_namespace',
                                '-install_name', '/bin/FrostlineAppGroups.dylib', ag_obj, '-o', agl, '-lSystem', '-lobjc',
                                '-framework', 'Foundation'])
                        shutil.copyfile(agl, Path(prefix) / 'bin/FrostlineAppGroups.dylib')
                        files['bin/FrostlineAppGroups.dylib'] = sha(Path(prefix) / 'bin/FrostlineAppGroups.dylib')
                        env['LINUX_DISPLAY_UITARGET_APP_GROUPS'] = '/bin/FrostlineAppGroups.dylib'
                        record['app_group_containers']['uitarget'] = {'dylib': '/bin/FrostlineAppGroups.dylib',
                                                                      'switch': 'FROSTLINE_UITARGET_APP_GROUPS=0 = off'}
                if args.share_sheet_in_process:
                    ss_source = SRC / 'linux-ui-observer/share_sheet.m'; ss_obj = run / 'share_sheet.o'
                    observer_command('share-sheet-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                            '-isysroot', sdk, '-fobjc-arc', '-fobjc-arc-exceptions', '-fblocks', '-O0', '-g', '-Wall', '-Wextra',
                            '-c', ss_source, '-o', ss_obj])
                    observer_objects.append(ss_obj)
                    record['share_sheet_in_process'] = {'source_sha256': sha(ss_source), 'embedded_in': '/bin/LinuxUIObserver.dylib',
                        'env': 'LINUX_UI_OBSERVER_SHARE_SHEET=1', 'label': 'STOPGAP until UIKit view services are hosted',
                        'mechanism': '-[SHSheetContext initWithActivityViewController:activityItems:] IMP: after the genuine init, the genuine '
                                     'setUseRemoteUIService:NO when ShareSheet chose the remote SharingViewService sheet'}
                if args.extension_registry:
                    er_source = SRC / 'linux-ui-observer/extension_registry.m'; er_obj = run / 'extension_registry.o'
                    observer_command('extension-registry-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                            '-isysroot', sdk, '-fobjc-arc', '-fobjc-arc-exceptions', '-fblocks', '-O0', '-g', '-Wall', '-Wextra',
                            '-c', er_source, '-o', er_obj])
                    observer_objects.append(er_obj)
                    record['extension_registry'] = {'source_sha256': sha(er_source), 'embedded_in': '/bin/LinuxUIObserver.dylib',
                        'env': 'LINUX_UI_OBSERVER_EXTENSION_REGISTRY=1', 'file': '$TMPDIR/frostline-extension-registry.json',
                        'mechanism': 'NSExtension/EXConcreteExtension matching class methods answered from a registry of app and runtime '
                                     '.appex Info.plists; STOPGAP: matches are logged, the returned array is empty until pkd forms are built'}
                if (args.share_sheet_in_process and (record.get('uitest_target_job') or {}).get('tag') == 'uitarget'
                        and fl_switch('FROSTLINE_UITARGET_SHARE_SHEET') != '0'):
                    # w3-fixes (DESIGN-w3-share-sheet.md): the share sheet in the UI test's app under test (launcher.c), which runs no
                    # observer: the same share_sheet.o (+ extension_registry.o) alone, switched on by the same observer switches
                    ssl = run / 'FrostlineShareSheet.dylib'
                    ss_objs = [ss_obj] + ([er_obj] if args.extension_registry else [])
                    command('share-sheet-link', [lane_root/lane['ld'], '-dylib', '-arch', 'arm64', '-platform_version',
                            'ios-simulator', '15.1', '26.5', '-syslibroot', sdk, '-undefined', 'error', '-twolevel_namespace',
                            '-install_name', '/bin/FrostlineShareSheet.dylib', *ss_objs, '-o', ssl, '-lSystem', '-lobjc',
                            '-framework', 'Foundation'])
                    shutil.copyfile(ssl, Path(prefix) / 'bin/FrostlineShareSheet.dylib')
                    files['bin/FrostlineShareSheet.dylib'] = sha(Path(prefix) / 'bin/FrostlineShareSheet.dylib')
                    env['LINUX_DISPLAY_UITARGET_SHARE_SHEET'] = '/bin/FrostlineShareSheet.dylib'
                    record['uitarget_share_sheet'] = {'dylib': '/bin/FrostlineShareSheet.dylib', 'objects': [p.name for p in ss_objs],
                        'env': 'LINUX_UI_OBSERVER_SHARE_SHEET=1, LINUX_UI_OBSERVER_EXTENSION_REGISTRY=1 (set by launcher.c in the uitarget job)',
                        'switch': 'FROSTLINE_UITARGET_SHARE_SHEET=0 = off'}
                if args.frame_clock_probe:   # lab 4 L4-0077 (diagnostic)
                    fc_source = SRC / 'linux-ui-observer/frame_clock_probe.m'; fc_obj = run / 'frame_clock_probe.o'
                    observer_command('frame-clock-probe-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                            '-isysroot', sdk, '-fobjc-arc', '-fblocks', '-O2', '-g', '-Wall', '-Wextra',
                            '-c', fc_source, '-o', fc_obj])
                    observer_objects.append(fc_obj)
                    record['frame_clock_probe'] = {'source_sha256': sha(fc_source), 'embedded_in': '/bin/LinuxUIObserver.dylib',
                        'env': 'LINUX_UI_OBSERVER_FRAME_CLOCK=1', 'scope': 'app child only, diagnostic'}
                # lab 3 0213: Swift concurrency deadlines in this host's Mach time units (always; inert on Apple's timebase)
                sd_source = SRC / 'linux-ui-observer/swift_deadline.m'; sd_obj = run / 'swift_deadline.o'
                observer_command('swift-deadline-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                        '-isysroot', sdk, '-fblocks', '-O0', '-g', '-Wall', '-Wextra', '-c', sd_source, '-o', sd_obj])
                observer_objects.append(sd_obj)
                # lab 3 v61 L3-0332: SpriteKit's Metal switch follows the device (always; FROSTLINE_SK_METAL_SWITCH=off in the app child
                # = off). Without a Metal device for SpriteKit, SKDefaults.enableMetal = NO in the registration domain, so SceneKit's
                # OpenGL overlay renderer exists (MEASURED Bananas: the overlay SKScene never updated; HUD, logo and sound actions ran)
                skm_source = SRC / 'linux-ui-observer/sk_metal_switch.m'; skm_obj = run / 'sk_metal_switch.o'
                observer_command('sk-metal-switch-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                        '-isysroot', sdk, '-fobjc-arc', '-fblocks', '-O2', '-g', '-Wall', '-Wextra', '-c', skm_source, '-o', skm_obj])
                observer_objects.append(skm_obj)
                record['sk_metal_switch'] = {'source_sha256': sha(skm_source), 'embedded_in': '/bin/LinuxUIObserver.dylib',
                    'kill_switch': 'FROSTLINE_SK_METAL_SWITCH=off (app child)'}
                record['swift_deadline'] = {'source_sha256': sha(sd_source), 'embedded_in': '/bin/LinuxUIObserver.dylib',
                    'mechanism': 'libswift_Concurrency imports dispatch_source_set_timer/dispatch_after_f rebound: uptime/monotonic times rescaled from the '
                                 'runtime\'s hard-coded 125/3 timebase to this host\'s mach_timebase_info'}
                sb_source = SRC / 'linux-ui-observer/status_bar.m'; sb_obj = run / 'status_bar.o'
                command('status-bar-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                        '-isysroot', sdk, '-fobjc-arc', '-fobjc-arc-exceptions', '-fblocks', '-O0', '-g', '-Wall', '-Wextra',
                        '-c', sb_source, '-o', sb_obj])
                observer_objects.append(sb_obj)
                if (record.get('uitest_target_job') or {}).get('tag') == 'uitarget' and fl_switch('FROSTLINE_UITARGET_STATUS_BAR') != '0':
                    # lab 2 t125: the status-bar module alone in the UI test's app under test (launcher.c), which runs no observer
                    sbl = run / 'FrostlineStatusBar.dylib'
                    command('status-bar-link', [lane_root/lane['ld'], '-dylib', '-arch', 'arm64', '-platform_version',
                            'ios-simulator', '15.1', '26.5', '-syslibroot', sdk, '-undefined', 'error', '-twolevel_namespace',
                            '-install_name', '/bin/FrostlineStatusBar.dylib', sb_obj, '-o', sbl, '-lSystem', '-lobjc',
                            '-framework', 'Foundation', '-framework', 'CoreGraphics', '-framework', 'QuartzCore', '-framework', 'UIKit'])
                    shutil.copyfile(sbl, Path(prefix) / 'bin/FrostlineStatusBar.dylib')
                    files['bin/FrostlineStatusBar.dylib'] = sha(Path(prefix) / 'bin/FrostlineStatusBar.dylib')
                    env['LINUX_DISPLAY_UITARGET_STATUS_BAR'] = '/bin/FrostlineStatusBar.dylib'
                    record['uitarget_status_bar'] = {'dylib': '/bin/FrostlineStatusBar.dylib', 'switch': 'FROSTLINE_UITARGET_STATUS_BAR=0 = off'}
                record['status_bar'] = {'source_sha256': sha(sb_source), 'embedded_in': '/bin/LinuxUIObserver.dylib',
                    'env': 'LINUX_UI_OBSERVER_STATUS_BAR=1', 'creates_window': 'one, UIWindowLevelStatusBar, never key; takes touches in the band only (tap-to-scroll-top, FROSTLINE_STATUS_BAR_TAP_TO_TOP=0 = off)',
                    'mechanism': 'genuine _UIStatusBar (UIKit visual provider for the screen) fed with +[_UIStatusBarData staticDisplayData] and the live local time'}
                dylib = observer_overlay or run / 'LinuxUIObserver.dylib'
                observer_command('observer-link', [lane_root/lane['ld'], '-dylib', '-arch', 'arm64', '-platform_version',
                        'ios-simulator', '15.1', '26.5', '-syslibroot', sdk, '-undefined', 'error',
                        '-twolevel_namespace', '-install_name', '/bin/LinuxUIObserver.dylib', obj, *observer_objects, text_input_obj, *addition_objs,
                        '-o', dylib, '-lSystem', '-lobjc', '-framework', 'Foundation', '-framework', 'UIKit',
                        '-framework', 'QuartzCore', '-framework', 'CoreGraphics', '-framework', 'IOKit',
                        '-framework', 'Network', '-framework', 'Security', '-framework', 'CFNetwork',
                        *(['-lc++', '-framework', 'CoreText'] if args.rnskia_include is not None else [])])
                info = h.describe_fixture(str(dylib))
                assert info['filetype'] == 'dylib' and info['cpusubtype'] == 0 and info['build']['platform_id'] == 7
                destination = Path(prefix) / 'bin/LinuxUIObserver.dylib'
                if observer_overlay is not None:
                    files['bin/LinuxUIObserver.dylib'] = overlay.copy_to_prefix(dylib, destination, overlay_doc['artifacts']['ui_observer'])
                    applied_overlays['ui_observer'] = files['bin/LinuxUIObserver.dylib']
                else:
                    shutil.copyfile(dylib, destination)
                    files['bin/LinuxUIObserver.dylib'] = sha(destination)
                nonce = secrets.token_hex(12)
                env.update(LINUX_CHILD_UI_OBSERVER='/bin/LinuxUIObserver.dylib',
                           LINUX_UI_OBSERVER_NONCE=nonce, LINUX_UI_OBSERVER_BUNDLE=receipt['bundle_id'])
                if not args.software_keyboard:   # canon4.9 P85: opt-out of the P10 hardware-keyboard mode
                    env['LINUX_UI_OBSERVER_HW_KEYBOARD'] = '1'
                if args.diag_verbs:   # canon4.10 P108
                    env['LINUX_UI_OBSERVER_DIAG_VERBS'] = '1'
                if args.share_sheet_in_process:
                    env['LINUX_UI_OBSERVER_SHARE_SHEET'] = '1'
                if args.accessibility_runtime:   # canon4.12: opt-in AX runtime (text_input.m)
                    env['FROSTLINE_AX_RUNTIME'] = '1'
                    record['accessibility_runtime'] = True
                elif args.no_lazy_accessibility_runtime:   # lab 4 L4-0130: default lazy (at the first tree read); this turns it off
                    env['FROSTLINE_AX_RUNTIME'] = '0'
                    record['accessibility_runtime'] = 'off'
                else:   # lab 4 L4-0132: default = lazy with UIKit's AX initialization (the bundles); axlazy says the same
                    env['FROSTLINE_AX_RUNTIME'] = 'bundles'
                    record['accessibility_runtime'] = 'lazy-bundles'
                if ax_ui.get('ApplicationAccessibilityEnabled') is False:   # off for every app process, not only at this boot (text_input.m ax_runtime_saved_off)
                    env['FROSTLINE_AX_START_OFF'] = '1'
                if args.extension_registry:
                    env['LINUX_UI_OBSERVER_EXTENSION_REGISTRY'] = '1'
                env['LINUX_UI_OBSERVER_STATUS_BAR'] = '1'
                # this observer waits for the app's registration itself (app_gate.h): the app starts beside it. In a hosted test the test's own
                # library comes before it
                if observer_overlay is None and not getattr(args, 'xct', None):
                    env['LINUX_DISPLAY_APP_GATE'] = '1'
                if cpu_list_count(args.cpu_list) < EARLY_SERVICE_CPUS:
                    env['LINUX_UI_OBSERVER_EARLY_CALENDAR'] = '0'
                if args.frame_clock_probe:
                    env['LINUX_UI_OBSERVER_FRAME_CLOCK'] = '1'
                if args.webkit_bridge:   # lab 4 L4-0003
                    wk_source = SRC / 'linux-webkit-bridge/webkit_bridge.m'; wk_obj = run / 'webkit_bridge.o'; wk_dylib = run / 'FrostlineWebKitBridge.dylib'
                    if 'webkit_bridge' not in overlay_paths:   # + the video QoS guard for WebKit's helpers (WebContent plays <video>, no observer)
                        for step, src, obj, opt in (('webkit-bridge-compile', wk_source, wk_obj, ['-O0']), ('webkit-vmc-qos-guard-compile', SRC / 'linux-ui-observer/vmc_qos_guard.m', run / 'webkit_vmc_qos_guard.o', ['-O2', '-DFL_VMC_QOS_HELPER_ONLY=1']), ('webkit-iosurface-oneway-compile', SRC / 'linux-ui-observer/iosurface_oneway.m', run / 'webkit_iosurface_oneway.o', ['-O2', '-DFL_IOSOW_HELPER_ONLY=1'])):
                            command(step, [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator', '-isysroot', sdk, '-fobjc-arc', '-fblocks', *opt, '-g', '-Wall', '-Wextra', '-c', src, '-o', obj])
                        command('webkit-bridge-link', [lane_root/lane['ld'], '-dylib', '-arch', 'arm64', '-platform_version',
                                'ios-simulator', '15.1', '26.5', '-syslibroot', sdk, '-undefined', 'error', '-twolevel_namespace',
                                '-install_name', '/bin/FrostlineWebKitBridge.dylib', wk_obj, run / 'webkit_vmc_qos_guard.o', run / 'webkit_iosurface_oneway.o', '-o', wk_dylib, '-lSystem', '-lobjc',
                                '-framework', 'Foundation', '-framework', 'UIKit'])
                    wk_info = h.describe_fixture(str(overlay_paths.get('webkit_bridge', wk_dylib)))
                    assert wk_info['filetype'] == 'dylib' and wk_info['build']['platform_id'] == 7
                    wk_dest = Path(prefix) / 'bin/FrostlineWebKitBridge.dylib'
                    install_provider('webkit_bridge', wk_dylib, wk_dest)
                    files['bin/FrostlineWebKitBridge.dylib'] = sha(wk_dest)
                    env['LINUX_CHILD_WEBKIT_BRIDGE'] = '/bin/FrostlineWebKitBridge.dylib'
                    if args.view_services:   # lab 2 C68: and in view-service jobs (launcher.c)
                        env['LINUX_DISPLAY_VIEW_SERVICE_WEBKIT_BRIDGE'] = '/bin/FrostlineWebKitBridge.dylib'
                    # lab 3 v74 L3-0383: and in the UI test's app under test (the uitarget UIKitApplication job, launcher.c): that
                    # app is its WKWebView's UI process (launch.py turns the bridge on by the target's own load commands)
                    if (record.get('uitest_target_job') or {}).get('tag') == 'uitarget':
                        env['LINUX_DISPLAY_UITARGET_WEBKIT_BRIDGE'] = '/bin/FrostlineWebKitBridge.dylib'
                    record['webkit_bridge'] = {'source_sha256': sha(wk_source), 'dylib_sha256': files['bin/FrostlineWebKitBridge.dylib'],
                        'native': wk_info, 'env': 'LINUX_CHILD_WEBKIT_BRIDGE (app child DYLD_INSERT_LIBRARIES, launcher.c)',
                        'uitarget': 'LINUX_DISPLAY_UITARGET_WEBKIT_BRIDGE' in env,
                        'mechanism': 'BrowserEngineKit factories -> posix_spawn of the genuine ExtensionKit helper; private '
                                     'org.frostline.webkit.* bootstrap name (provider L4-0002); helper NSExtensionMain interposed -> '
                                     'ExtensionEventHandler; WebKit2GPUProcessForDOMRendering=NO; helpers: video QoS guard (vmc_qos_guard.m, off with FROSTLINE_VIDEO_QOS_GUARD=0), one-way IOSurface use counts (iosurface_oneway.m, off with FROSTLINE_IOSURFACE_ONEWAY=0)'}
                if args.status_bar_time:
                    env['LINUX_UI_OBSERVER_STATUS_BAR_TIME'] = args.status_bar_time
                    record['status_bar_time'] = args.status_bar_time
                if args.status_bar_host:
                    sb_data = host_status_bar()
                    (Path(prefix) / 'frames/frostline-status-bar.json').write_text(json.dumps(sb_data, sort_keys=True) + '\n')
                    env['LINUX_UI_OBSERVER_STATUS_BAR_DATA'] = '/frames/frostline-status-bar.json'
                    record['status_bar_host'] = {'file': 'frames/frostline-status-bar.json', 'initial': sb_data,
                        'mechanism': 'observer copies staticDisplayData entries and sets cellular/wifi/battery through their genuine setters; re-read each minute'}
                record['observer_additions'] = [{'source': '%s/%s' % (p.parent.parent.name, p.name), 'source_sha256': sha(p),
                                                 'embedded_in': '/bin/LinuxUIObserver.dylib'} for p in addition_sources]
                record['text_input'] = {'source_sha256': sha(text_input_source), 'embedded_in': '/bin/LinuxUIObserver.dylib',
                    'mechanism': 'Text command channel /frames/frostline-text-cmd-<n>.txt (type/backspace/clear/return/query) on the main queue via the real UIKit text-input API.'}
                record['ui_hardware_keyboard'] = {'enabled': not args.software_keyboard, 'mechanism': 'LINUX_UI_OBSERVER_HW_KEYBOARD=1; the observer reports +[UIKeyboard isInHardwareKeyboardMode] YES once a UITextField is first responder (the transport owns a real page-7/usage-6 keyboard service)'}
                if args.late_ui_observer:
                    env['LINUX_UI_OBSERVER_LATE_CAPTURE']='1'
                record['ui_observer'] = {'source_sha256': sha(source), 'native': info, 'nonce': nonce,
                    'mechanism': 'Owned child-only DYLD_INSERT_LIBRARIES instrumentation; main-queue observation of existing windows.',
                    'creates_windows_or_input': False,
                    'creates_windows_itself': False, 'sends_user_input': False, 'ui_credit': False}
                if observer_overlay is not None:
                    record['ui_observer']['artifact_origin'] = 'dev-overlay'
                record['input_observer'] = {'source_sha256': sha(input_source), 'embedded_in': '/bin/LinuxUIObserver.dylib',
                    'mechanism': 'Read-only hierarchy/context probe plus UIApplication sendEvent receipt hook; no action or JS invocation.'}
                record['hid_receipts'] = {'source_sha256': sha(hid_receipts_source), 'embedded_in': '/bin/LinuxUIObserver.dylib',
                    'mechanism': 'Read-only receipts at the registered IOKit callback trampoline, UIKit receive/signal/drain, context-to-window resolution, environment enqueue, and dispatcher wake.'}
                record['skia_fallback'] = {'source_sha256': sha(skia_source), 'native': info,
                    'embedded_in': '/bin/LinuxUIObserver.dylib',
                    'mechanism': 'Child-only injected hook of -[SkiaUIView willMoveToSuperview:] when MTLCreateSystemDefaultDevice returns nil.',
                    'effect': 'Calls the superclass lifecycle method and leaves the Skia view implementation null; Skia canvases are blank.',
                    'app_or_bundle_modified': False} if args.rnskia_include is None else {
                    'source_sha256': sha(skia_source), 'native': info, 'embedded_in': '/bin/LinuxUIObserver.dylib',
                    'rnskia_include': str(args.rnskia_include),
                    'mechanism': 'Throttled CPU canvas provider: RNSkView._canvasProvider replaced after the app factory runs when Metal is nil; '
                                 'skip-unchanged, coalesce, FROSTLINE_SKIA_FPS cap (10), rasterize on one dedicated render pthread.',
                    'effect': 'Skia view pictures are rasterized on the CPU off the main thread and presented as BGRA CGImage CALayer contents.',
                    'app_or_bundle_modified': False}
                # scroll-load r1: the observer's window samples are off: nothing asks for them, nor for a diagnostic mode that
                # needs them (ui_observer.m)
                record['ui_observer']['observation_delays_seconds']=[]
                record['ui_observer']['late_observation_delays_seconds']=[]
                record['ui_observer']['launch_mode']='unassisted'
                record['ui_observer']['system_launch_qualified']=False
                record['ui_observer']['app_lifecycle_input']=False
                record['ui_observer']['capture_unregistered_delegate_window']=False
                record['ui_observer']['unregistered_capture_scope']='Offscreen existing app-owned layer only; no layout/visibility/scene changes, system-display or interaction credit.'
            display_overlay = overlay_paths.get('display_host')

            def display_command(name, argv):
                if display_overlay is None:
                    command(name, argv)

            objects = []
            record['display_provider'] = {'kind': 'experimental-software-display-host',
                                          'sources': {name: sha(provider_sources / name) for name in ['bootstrap_wire.h', 'ca_display_wire.h', 'ca_display_info.h', 'screen_geometry.h', 'spawn_env.h', 'secret_env_file.h', 'secret_args_file.h']}, 'ui_credit': False,
                                          'simulator_screen_input': 'DisplayHost exports SIMULATOR_MAINSCREEN_WIDTH/HEIGHT/SCALE from its allocated framebuffer before child exec; inherited conflicts refuse. UIKit getters and app window geometry are not replaced.'}
            record['display_provider']['bootstrap_evidence'] = {
                'raw_request_files_max': args.bootstrap_evidence_files,
                'configured': args.bootstrap_evidence_files != BOOTSTRAP_EVIDENCE_DEFAULT,
                'request_bound': 1048576, 'all_requests_decoded_answered_logged': True,
                'always_written': ['bootstrap-unsupported.msg on unknown framing', 'uis-independent-audit.msg']}
            for name in ['display.c', 'linux_child.c', 'launcher.c']:
                source = provider_sources / name; obj = run / (name + '.o')
                record['display_provider']['sources'][name] = sha(source)
                display_command('display-compile-' + name, [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                        '-isysroot', sdk, '-fblocks', *(['-DARM_UIS_INITIALIZATION=1'] if args.uis_initialization else []),
                        *(['-DARM_FRONTBOARD_PROVIDER=1'] if args.frontboard_host_scene else []),
                        '-DARM_UIS_EVIDENCE_BOUND=1024',  # text-field focus churn: 4 rows per keyboard change
                        *(['-DARM_KEYBOARD_ARBITER=1'] if args.uis_initialization and args.frontboard_host_scene else []),
                        *(['-DARM_SYSTEM_ALERT=1'] if args.uis_initialization and args.frontboard_host_scene and args.genuine_ca_server else []),
                        *(['-DARM_GENUINE_CA=1'] if args.genuine_ca_server else []),
                        *(['-DARM_GENUINE_CA_FIRST_FRAME=1'] if args.first_hosted_frame else []),
                        *(['-DARM_GENUINE_CA_FOLLOW_SCENE=1'] if args.follow_hosted_scene else []),
                        *(['-DARM_GENUINE_CA_OWNED_PORTRAIT=1'] if args.compose_hosted_scene else []),
                        *(['-DARM_HID_DELIVERY_REFUSAL=1', '-DARM_HID_OBSERVER_REFUSAL=1'] if args.hid_delivery_transport_refusal else []),
                        *(['-DARM_BKS_KEYBOARD_SERVICE=1'] if args.bks_keyboard_service else []),
                        *(['-DARM_IOHID_TRANSPORT=1', '-DARM_IOHID_TRANSPORT_PUBLISH=1'] if args.iohid_transport else []),
                        *(['-DARM_BOOTSTRAP_UNKNOWN_ROUTINE_REPLY=1'] if args.bootstrap_unknown_routine_reply else []),  # lab 3 0181
                        *(['-DARM_RUNNINGBOARD_STUB=1'] if args.runningboard_stub else []),  # lab 3 0184
                        *(['-DARM_TCCD_STUB=1'] if args.tccd_stub else []),  # lab 3 0189
                        *(['-DARM_MC_SEED=1'] if args.mc_effective_settings else []),  # lab 3 0190 (P117)
                        *(['-DARM_BOOTSTRAP_EVIDENCE_MAX_FILES=%d' % args.bootstrap_evidence_files]
                          if args.bootstrap_evidence_files != BOOTSTRAP_EVIDENCE_DEFAULT else []),
                        '-O0', '-g', '-Wall', '-Wextra', '-c', source, '-o', obj])
                objects.append(obj)
            if args.uis_initialization and args.frontboard_host_scene:
                # com.apple.UIKit.KeyboardManagement.hosted (SpringBoard on a real simulator): without it
                # _UIRemoteKeyboards fails over and over and resigns the focused text field.
                arbiter_source = provider_sources / 'keyboard_arbiter.m'
                record['display_provider']['sources']['keyboard_arbiter.m'] = sha(arbiter_source)
                record['keyboard_arbiter'] = {'source_sha256': sha(arbiter_source), 'service': 'com.apple.UIKit.KeyboardManagement.hosted'}
                arbiter_obj = run / 'keyboard_arbiter.o'
                display_command('keyboard-arbiter-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                        '-isysroot', sdk, '-fobjc-arc', '-fblocks', '-O0', '-g', '-Wall', '-Wextra',
                        '-c', arbiter_source, '-o', arbiter_obj])
                objects.append(arbiter_obj)
                if args.genuine_ca_server:
                    # lab 2 C47: com.apple.SBUserNotification (SpringBoard's CFUserNotification server): system alerts such as
                    # the genuine tccd's permission prompts, drawn above the app by DisplayHost and answered by a tap.
                    alert_source = provider_sources / 'system_alert.m'; alert_obj = run / 'system_alert.o'
                    record['display_provider']['sources']['system_alert.m'] = sha(alert_source)
                    record['system_alert'] = {'source_sha256': sha(alert_source), 'service': 'com.apple.SBUserNotification',
                        'policy': args.system_alert_policy, 'state': '/frames/frostline-system-alert.json'}
                    if args.system_alert_policy != 'interactive':
                        env['LINUX_DISPLAY_SYSTEM_ALERT_POLICY'] = args.system_alert_policy
                    display_command('system-alert-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                            '-isysroot', sdk, '-fobjc-arc', '-fobjc-arc-exceptions', '-fblocks', '-O0', '-g', '-Wall', '-Wextra',
                            '-I', provider_sources, '-c', alert_source, '-o', alert_obj])
                    objects.append(alert_obj)
                    # lab 2 C51: com.apple.usernotifications.usernotificationsettingsservice (SpringBoard's): notification
                    # sources/settings/authorization for usernotificationsd through UserNotificationsServer's own listener and
                    # settings service, over a provider section store (no BBServer); frameworks load on first connection.
                    if args.audio_server:   # lab 2 C78: com.apple.audio.audiohald in DisplayHost
                        ahs_source = provider_sources / 'audio_server.c'; ahs_obj = run / 'audio_server.o'
                        record['display_provider']['sources']['audio_server.c'] = sha(ahs_source)
                        record['audio_server'] = {'source_sha256': sha(ahs_source), 'service': 'com.apple.audio.audiohald',
                            'sink': 'null', 'label': 'EXPERIMENT'}
                        dev_dylib = child_env.get('FROSTLINE_CHILD_ENV_FL_AUDIO_SERVER_DYLIB', '')   # lab dev only: a dlopened build
                        env['LINUX_DISPLAY_AUDIO_SERVER'] = dev_dylib if dev_dylib.startswith('/') else '1'
                        # lab 2 C109: the device's mixed output as one 16-bit WAV on the device clock (+ device.json: epoch on the
                        # device clocks, underruns), /frames/audio, from the first output StartIO; `frostline audio` reads it and
                        # `down` keeps it in the run directory. FROSTLINE_AUDIO_CAPTURE=0 (runner env or FROSTLINE_CHILD_ENV_) = off.
                        if fl_switch('FROSTLINE_AUDIO_CAPTURE') != '0':   # canon4.29: P294's reader
                            env['LINUX_DISPLAY_AUDIO_CAPTURE'] = '/frames/audio'
                            record['audio_server']['capture'] = {'dir': '/frames/audio', 'file': 'device.wav', 'sidecar': 'device.json',
                                                                 'format': 's16le 48000 Hz stereo', 'clock': 'device (mach_absolute_time)'}
                        display_command('audio-server-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                                '-isysroot', sdk, '-fblocks', '-O1', '-g', '-Wall', '-Wextra', '-Wno-unused-parameter',
                                '-c', ahs_source, '-o', ahs_obj])
                        objects.append(ahs_obj)
                    isr_source = provider_sources / 'iosurface_remote.c'; isr_obj = run / 'iosurface_remote.o'
                    record['display_provider']['sources']['iosurface_remote.c'] = sha(isr_source)
                    record['iosurface_remote'] = {'source_sha256': sha(isr_source), 'service': 'com.apple.IOSurface.Remote',
                        'surfaces': 'runtime IOSurface framework in-process functions; memory shared as xpc_shmem', 'label': 'EXPERIMENT'}
                    display_command('iosurface-remote-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                            '-isysroot', sdk, '-fblocks', '-O0', '-g', '-Wall', '-Wextra', '-Wno-unused-parameter',
                            '-c', isr_source, '-o', isr_obj])
                    objects.append(isr_obj)
                    nset_source = provider_sources / 'notification_settings.m'; nset_obj = run / 'notification_settings.o'
                    record['display_provider']['sources']['notification_settings.m'] = sha(nset_source)
                    record['notification_settings'] = {'source_sha256': sha(nset_source),
                        'service': 'com.apple.usernotifications.usernotificationsettingsservice',
                        'store': '~/Library/BulletinBoard/FrostlineSectionInfo.plist'}
                    display_command('notification-settings-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                            '-isysroot', sdk, '-fobjc-arc', '-fobjc-arc-exceptions', '-fblocks', '-O0', '-g', '-Wall', '-Wextra',
                            '-Wno-unused-parameter', '-c', nset_source, '-o', nset_obj])
                    objects.append(nset_obj)
            if args.runningboard_stub:
                if not args.uis_initialization:
                    raise RuntimeError('--runningboard-stub needs --uis-initialization')
                rb_source = provider_sources / 'runningboard_stub.m'; rb_obj = run / 'runningboard_stub.o'
                record['display_provider']['sources']['runningboard_stub.m'] = sha(rb_source)
                record['runningboard_stub'] = {'source_sha256': sha(rb_source), 'service': 'com.apple.runningboard',
                    'env': 'LINUX_DISPLAY_RUNNINGBOARD_STUB=1 (DisplayHost only, unset before child exec)',
                    'semantics': 'handshake handle for the peer; assertions granted, never expired; own state running-active, '
                                 'endowment com.apple.frontboard.visibility; no state pushes'}
                env['LINUX_DISPLAY_RUNNINGBOARD_STUB'] = '1'
                display_command('runningboard-stub-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                        '-isysroot', sdk, '-fobjc-arc', '-fobjc-arc-exceptions', '-fblocks', '-O0', '-g', '-Wall', '-Wextra',
                        '-c', rb_source, '-o', rb_obj])
                objects.append(rb_obj)
            if args.tccd_stub:
                if not args.uis_initialization:
                    raise RuntimeError('--tccd-stub needs --uis-initialization')
                tc_source = provider_sources / 'tccd_stub.c'; tc_obj = run / 'tccd_stub.o'
                record['display_provider']['sources']['tccd_stub.c'] = sha(tc_source)
                record['tccd_stub'] = {'source_sha256': sha(tc_source), 'services': ['com.apple.tccd', 'com.apple.tccd.system'],
                    'env': 'LINUX_DISPLAY_TCCD_STUB=1 (DisplayHost only, unset before child exec)',
                    'prompt_answer': 'denied', 'state': str(run / 'tccd-state.jsonl'),
                    'semantics': 'kTCCServiceUbiquity/Liverpool allowed; others not determined until a prompting request; '
                                 'prompt answers recorded per executable and service for the run; do_not_cache on every reply'}
                env['LINUX_DISPLAY_TCCD_STUB'] = '1'
                env['LINUX_DISPLAY_TCCD_PROMPT_ANSWER'] = 'denied'
                env['LINUX_DISPLAY_TCCD_STATE'] = str(run / 'tccd-state.jsonl')
                display_command('tccd-stub-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                        '-isysroot', sdk, '-fblocks', '-O0', '-g', '-Wall', '-Wextra', '-c', tc_source, '-o', tc_obj])
                objects.append(tc_obj)
            if args.mc_effective_settings:   # lab 3 0190 (canon4.11 P117)
                if not args.uis_initialization or not args.runtime_base_layer:
                    raise RuntimeError('--mc-effective-settings needs --uis-initialization and --runtime-base-layer')
                ms_source = provider_sources / 'mc_seed.c'; ms_obj = run / 'mc_seed.o'
                record['display_provider']['sources']['mc_seed.c'] = sha(ms_source)
                record['mc_seed'] = {'source_sha256': sha(ms_source), 'env': 'LINUX_DISPLAY_MC_SEED=1 (DisplayHost only)',
                    'semantics': 'EffectiveUserSettings.plist = +[MCRestrictionManager newEffectiveSettingsByApplyingRestrictions:'
                                 'defaultRestrictions toSettings:defaultSettings], written once if absent'}
                env['LINUX_DISPLAY_MC_SEED'] = '1'
                display_command('mc-seed-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                        '-isysroot', sdk, '-O0', '-g', '-Wall', '-Wextra', '-c', ms_source, '-o', ms_obj])
                objects.append(ms_obj)
            if args.iohid_transport:
                iohid_sources = SRC / 'arm-iohid-transport'
                for name in ['iohid_transport.h', 'iohid_ring.h', 'iohid_transport.c',
                             'iohid_scratch_serializer.h', 'iohid_scratch_serializer.c',
                             'iohid_touch_injector.h', 'iohid_touch_injector.m', 'plan_claim.h', 'touch_log.h', 'person_keys.h']:
                    record['display_provider']['sources']['arm-iohid-transport/' + name] = sha(iohid_sources / name)
                obj = run / 'iohid-transport.o'
                display_command('iohid-transport-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                        '-isysroot', sdk, '-fblocks', '-DARM_IOHID_TRANSPORT_PUBLISH=1', '-O0', '-g', '-Wall', '-Wextra',
                        '-c', iohid_sources / 'iohid_transport.c', '-o', obj])
                objects.append(obj)
                scratch_obj = run / 'iohid-scratch-serializer.o'
                display_command('iohid-scratch-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                        '-isysroot', sdk, '-fblocks', '-O0', '-g', '-Wall', '-Wextra',
                        '-c', iohid_sources / 'iohid_scratch_serializer.c', '-o', scratch_obj])
                objects.append(scratch_obj)
                touch_obj = run / 'iohid-touch-injector.o'
                record['display_provider']['sources']['arm-iohid-transport/fl_dir_watch.h'] = sha(FL_DIR_WATCH_H)
                display_command('iohid-touch-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                        '-isysroot', sdk, '-fobjc-arc', '-fobjc-arc-exceptions', '-fblocks',
                        '-O0', '-g', '-Wall', '-Wextra', '-include', FL_DIR_WATCH_H, '-c',
                        iohid_sources / 'iohid_touch_injector.m', '-o', touch_obj])
                objects.append(touch_obj)
            if args.uis_initialization:
                uis_sources = SRC / 'arm-uis-initialization'
                for name in ['initialization.h', 'listener.h']:
                    record['display_provider']['sources']['arm-uis-initialization/' + name] = sha(uis_sources / name)
                for name in ['initialization.m', 'listener.m']:
                    source = uis_sources / name
                    obj = run / ('uis-' + name + '.o')
                    record['display_provider']['sources']['arm-uis-initialization/' + name] = sha(source)
                    display_command('uis-compile-' + name, [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                            '-isysroot', sdk, '-fobjc-arc', '-fblocks', '-O0', '-g', '-Wall', '-Wextra',
                            *(['-DCV_HID_TOLERANT=1'] if args.hid_tolerant_connections else []),
                            '-c', source, '-o', obj])
                    objects.append(obj)
            if args.frontboard_host_scene:
                bridge_sources = SRC / 'arm-frontboard-provider'
                for name in ['provider_bridge.h', 'host_scene.h', 'cv_client_settings_consumer.h', 'pin_memo.h']:
                    record['display_provider']['sources']['arm-frontboard-provider/' + name] = sha(bridge_sources / name)
                for name in ['provider_bridge.m', 'host_scene.m', 'cv_client_settings_consumer.m']:
                    source = bridge_sources / name; obj = run / ('frontboard-' + name + '.o')
                    record['display_provider']['sources']['arm-frontboard-provider/' + name] = sha(source)
                    display_command('frontboard-compile-' + name, [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                            '-isysroot', sdk, '-fobjc-arc', '-fblocks', '-O0', '-g', '-Wall', '-Wextra',
                            *(['-include', FL_DIR_WATCH_H] if name == 'host_scene.m' else []),   # lab 3 v176: the /frames watch
                            *(['-DARM_GENUINE_CA_FIRST_FRAME=1', '-I', SRC / 'arm-genuine-ca', '-I', bridge_sources,
                               '-I', SRC / 'arm-ca-fixture/fixture'] if args.first_hosted_frame else []),
                            *(['-DARM_GENUINE_CA_LATE_FRAMES=1'] if args.late_hosted_frames else []),
                            *(['-DARM_GENUINE_CA_FOLLOW_SCENE=1'] if args.follow_hosted_scene else []),
                            *(['-DARM_GENUINE_CA_OWNED_PORTRAIT=1', '-fobjc-arc-exceptions'] if args.compose_hosted_scene else []),
                            *(['-DARM_GENUINE_CA_EARLY_CLOCKS=1'] if args.early_hosted_frame_clocks else []),
                            *(['-DARM_GENUINE_CA_FIRST_FRAME_RETRY=1'] if args.first_frame_retry else []),  # lab 3 0182
                            *(['-DARM_FB_TOLERANT_ACTIONS=1'] if args.frontboard_tolerant_actions else []),  # lab 3 0191
                            '-c', source, '-o', obj])
                    objects.append(obj)
                if args.compose_hosted_scene:
                    # Root C snapshot authority (pure C, no Apple calls) and the reviewed policy header.
                    for name in ['owned_scene_snapshot.h', 'owned_scene_snapshot.c']:
                        record['display_provider']['sources']['arm-frontboard-provider/' + name] = sha(bridge_sources / name)
                    record['display_provider']['sources']['arm-genuine-ca/owned_portrait_policy.h'] = sha(SRC / 'arm-genuine-ca/owned_portrait_policy.h')
                    obj = run / 'frontboard-owned_scene_snapshot.c.o'
                    display_command('frontboard-compile-owned_scene_snapshot.c', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                            '-isysroot', sdk, '-O0', '-g', '-Wall', '-Wextra', '-I', SRC / 'arm-genuine-ca',
                            '-c', bridge_sources / 'owned_scene_snapshot.c', '-o', obj])
                    objects.append(obj)
            # canon4.3 glass ON: lab 2's CPU Liquid Glass in DisplayHost's QuartzCore (vtable render() slots for
            # glass/variableBlur, the 5 inputBackdropAware reads; result into CA's pushed surface ctx+0x2b0).
            for gname in ['glass_ca.c', 'glass_cpu.c']:
                gsrc = SRC / 'arm-display/glass' / gname; gobj = run / ('glass-' + gname[:-2] + '.o')
                display_command('glass-displayhost-compile-' + gname[:-2], [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                        '-isysroot', sdk, '-O3', '-g', '-Wall', '-Wextra', '-c', gsrc, '-o', gobj])
                objects.append(gobj)
                record['display_provider']['sources']['arm-display/glass/' + gname] = sha(gsrc)
            record['display_provider']['sources']['arm-display/glass/glass_cpu.h'] = sha(SRC / 'arm-display/glass/glass_cpu.h')
            record['display_provider']['sources'].update({'arm-display/glass/' + h: sha(SRC / 'arm-display/glass' / h) for h in ['native_space.h', 'glass_said.h', 'sdf_grid.h', 'sdf_grid_cache.h']})   # glass-artifact; np1 2a (glass_hint.m's too)
            record['display_provider']['sources']['arm-genuine-ca/dh_image.h'] = sha(SRC / 'arm-genuine-ca/dh_image.h')   # lab 2 t176
            record['display_provider']['sources']['arm-genuine-ca/cached_images.h'] = sha(SRC / 'arm-genuine-ca/cached_images.h')
            record['display_provider']['sources']['arm-genuine-ca/file_digest.h'] = sha(SRC / 'arm-genuine-ca/file_digest.h')
            if args.genuine_ca_server:
                genuine_sources = SRC / 'arm-genuine-ca'
                for name in ['genuine_ca_startup.h', 'genuine_ca_output.h', 'genuine_ca_output.m', 'sw_fill18.h', 'sw_raster_pool.h', 'sw_sdf_memo.h', 'sw_hidden_skip.h', 'sw_secure_display.h', 'sw_ignore_alpha.h', 'sw_minify.h', 'sw_surface_clear.h', 'sw_backdrop_luma.h', 'display_scale.h', 'dh_image.h']:
                    record['display_provider']['sources']['arm-genuine-ca/' + name] = sha(genuine_sources / name)
                record['display_provider']['sources']['arm-ca-fixture/fixture/ca_fixture_api.h'] = sha(SRC / 'arm-ca-fixture/fixture/ca_fixture_api.h')
                obj = run / 'genuine-ca-output.o'
                display_command('genuine-ca-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                        '-isysroot', sdk, '-fobjc-arc', '-fblocks', '-O2', '-g', '-Wall', '-Wextra',
                        *(['-fobjc-arc-exceptions'] if args.compose_hosted_scene else []),
                        '-I', SRC / 'arm-frontboard-provider', '-I', SRC / 'arm-ca-fixture/fixture',
                        '-c', genuine_sources / 'genuine_ca_output.m', '-o', obj])
                objects.append(obj)
            if args.hid_delivery_transport_refusal:
                hid_sources = SRC / 'arm-hid-delivery'
                record['display_provider']['hid_tolerant_connections'] = bool(args.hid_tolerant_connections)  # lab 3 0177
                for name in HID_SOURCE_PINS:
                    digest = sha(hid_sources / name)
                    assert digest == HID_SOURCE_PINS[name], name + ' differs from its pinned HID role target'
                    record['display_provider']['sources']['arm-hid-delivery/' + name] = digest
                for role, name in [('delivery', 'hid_delivery.m'), ('observer', 'hid_observer.m')]:
                    obj = run / ('hid-' + role + '.o')
                    display_command('hid-' + role + '-compile', [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                            '-isysroot', sdk, '-fobjc-arc', '-fblocks', '-O0', '-g', '-Wall', '-Wextra',
                            *(['-DCV_HID_TOLERANT=1'] if args.hid_tolerant_connections else []),
                            '-c', hid_sources / name, '-o', obj])
                    objects.append(obj)
            if args.bks_keyboard_service:
                keyboard_sources = SRC / 'arm-keyboard-service'
                for name in KEYBOARD_SOURCE_PINS:
                    digest = sha(keyboard_sources / name)
                    assert digest == KEYBOARD_SOURCE_PINS[name], name + ' differs from pinned keyboard source'
                    record['display_provider']['sources']['arm-keyboard-service/' + name] = digest
                for name in ['keyboard_service.m', 'keyboard_store.c']:
                    obj = run / (name + '.o')
                    display_command('keyboard-compile-' + name, [lane_root/lane['clang'], '-target', 'arm64-apple-ios15.1-simulator',
                            '-isysroot', sdk, *(['-fobjc-arc', '-fobjc-arc-exceptions'] if name.endswith('.m') else []),
                            '-fblocks', '-O0', '-g', '-Wall', '-Wextra', '-Werror',
                            '-c', keyboard_sources / name, '-o', obj])
                    objects.append(obj)
            executable = display_overlay or run / 'DisplayHost'
            display_command('display-link', [lane_root/lane['ld'], '-arch', 'arm64', '-platform_version', 'ios-simulator',
                    '15.1', '26.5', '-syslibroot', sdk, '-undefined', 'error', '-twolevel_namespace',
                    *objects, '-o', executable, '-lSystem',
                    *(['-lobjc', '-framework', 'Foundation', '-framework', 'CoreGraphics'] if args.uis_initialization else []),
                    *(['-framework', 'QuartzCore'] if args.genuine_ca_server else []),
                    *(['-framework', 'CoreText'] if args.genuine_ca_server and args.uis_initialization and args.frontboard_host_scene else []),   # lab 2 C47
                    *(['-framework', 'IOKit', '-framework', 'CoreFoundation'] if args.iohid_transport else [])])
            record['display_provider']['native'] = h.describe_fixture(str(executable))
            h.require_runnable(record['display_provider']['native'])
            destination = Path(prefix) / 'bin/DisplayHost'
            if display_overlay is not None:
                files['bin/DisplayHost'] = overlay.copy_to_prefix(executable, destination, overlay_doc['artifacts']['display_host'])
                applied_overlays['display_host'] = files['bin/DisplayHost']
                record['display_provider']['artifact_origin'] = 'dev-overlay'
            # Without an overlay there is no copy in the prefix: what starts is the one below, outside the guest's write roots, and the
            # prefix lies in memory (3.5 MiB a device that nobody opened but the check at the run's end).
            if display_overlay is not None:
                record['dev_overlay']['display_host_generation'] = run.name
                record['dev_overlay']['display_host_sha256'] = files['bin/DisplayHost']
            # Every generation, the persistent DeviceHost's too (lab 3 v160: its requests come over the private channel), must
            # execute the verified provider even after a prior app could write prefix/bin.
            guest_policy = load('guest_policy', guest_policy_source)
            # The verified copy lives in this device's own namespace folder (beside p and native, outside both write roots), which
            # run.sh removes when the launch ends (nsprune own; stale ones at the next up). #1023 review C: copies a SIGKILLed runner
            # left behind go now; this runner's own copy stays locked while it runs
            if dns_namespace is None:
                raise RuntimeError('the DisplayHost bootstrap needs the launch namespace (--dns-sd-build)')
            record['display_bootstrap_swept'] = guest_policy.sweep_bootstrap_dirs(dns_namespace)
            bootstrap_dir = tempfile.TemporaryDirectory(prefix=guest_policy.BOOTSTRAP_PREFIX, dir=dns_namespace)
            bootstrap_lock = guest_policy.hold_bootstrap_dir(bootstrap_dir.name)   # noqa: F841 - held until exit
            bootstrap = Path(bootstrap_dir.name) / 'DisplayHost'
            if display_overlay is not None:
                overlay.copy_to_prefix(executable, bootstrap, overlay_doc['artifacts']['display_host'])
            else:
                shutil.copyfile(executable, bootstrap)
            bootstrap.chmod(0o500)
            raw = [build['artifacts'][h.MLDR]['path'], str(bootstrap), build['artifacts'][h.MLDR]['path'],
                   str(app_copy / receipt['executable']), env['__mldr_sockpath'], prefix, *app_arguments]
            # The client and its Linux child inherit this write boundary. Only this new run (and the folders below) accept writes;
            # SEC-H2: of the device's own data only its Indium shader cache (indium_cache_grant), never R/tmp.
            argv = APP_LIMITS + [os.sys.executable, '-B', '-I', str(guest_guard), '--allow-output', str(run),
                            *(x for d in ([] if overlay_mode else indium_cache_grant(args.device_data, args.child_env))
                              for x in ('--allow-output', d)),
                            *(x for d in (xct or {}).get('writable', []) for x in ('--allow-output', d)),   # test --same-path-rw
                            *(['--allow-output', str(msl_requests)] if msl_requests else []),
                            *(x for d in (('p', 'native') if dns_namespace else ()) for x in ('--allow-output', str(dns_namespace / d))), '--', *raw]
        else:
            argv = APP_LIMITS + [build['artifacts'][h.MLDR]['path'], str(app_copy / receipt['executable']), *app_arguments]
        if xct:
            argv = configure_xct_launch(xct, argv, env, app_copy, receipt['executable'],
                                        args.software_display, test_copy, record, run)
        barrier()
        if bootstrap is not None:
            # The wrapper applies the same source guard, then hands the verified DisplayHost bootstrap the nested
            # ruleset that each guest child enters before its exec. A launch without the guard here is refused.
            at = argv.index(str(INFRA / 'arm-cpu-query/source_guard.py'))
            argv[at:at + 1] = [str(guest_policy_source), '--source-guard', argv[at],
                               '--display-bootstrap', str(bootstrap)]
        if overlay_doc is not None:
            overlay_doc['applied'] = applied_overlays
            overlay.write_applied(control, overlay_doc)
        record['launch'] = {'argv': argv, 'env': env, 'timeout_seconds': args.seconds, 'app_arguments': len(app_arguments)}
        launch_secrets['argv_mask'] = secret_argv_mask(argv, app_arguments, launch_secrets)   # save() records it masked
        if args.software_display:
            record['launch']['guest_child_policy'] = 'required' if bootstrap is not None else 'missing'
        save()
        control_launch_write(control, argv, env, args.device_host)   # lab 3 v163: what `frostline exec` reads
        preparation_stage('compiled-linked')   # lab 4 L4-0047: splits the old launch-ready interval
        if dns_process is not None:
            dns_sd_ready(dns_process, record)
            save()
            preparation_stage('dns-sd-ready')
        # canon4.6 --relaunch-requests: generation N+1 re-runs the same DisplayHost argv after generation N's chain has
        # exited, on a fresh darlingserver (one kept across generations leaked ~120 fds and ~45 MB per killed app and hung
        # or aborted a later DisplayHost: c4.6-r0/r1). The DNS-SD daemon, the prefix and this runner stay.
        if _VERDICTS is not None:   # lab 4 L4-0047
            _VERDICTS.flush()
            record['verdicts'] = _VERDICTS.summary()
            save()
        preparation_stage('launch-ready')
        generation, start, snapshots, relaunch, servers = 1, time.monotonic(), [], None, []
        demand_page_init(Path(prefix) / 'frames')   # active-density r7: render on demand needs the page before DisplayHost
        seeded = seed_frames(Path(prefix) / 'frames')
        net_waiting(prefix, launch_secrets)
        # clear_state relaunch requests restore the app data container as this runner seeded it (Maestro clearState)
        users = Path(prefix) / 'Users/runner'
        # lab 2 C116: a link (the var link) is kept as a link (str = its target), and nothing below a linked directory is taken
        users_seed = [(str(rel), data) for rel, data in guest_tree(guest_root(prefix), users)]
        standby_seed = standby_seed_id = standby_home = None
        geo_dir = geo_cache_dir(args)
        restore_saved(args, record, view_channel, prefix, users, {rel for rel, data in users_seed if data is not None}, geo_dir)
        view_channel = None
        save()
        if fl_switch('FROSTLINE_GROUP_CONTAINERS_MCM') != '0':   # lab 2 C106 ("On My iPhone"); canon4.28: or FROSTLINE_CHILD_ENV_
            try:
                record['group_containers_mcm'] = publish_group_containers(users)
            except Exception as error:   # noqa: BLE001 - never fails a launch
                record['group_containers_mcm'] = {'error': repr(error)[:300]}
            save()
        if args.standby_claim:
            standby_seed, standby_seed_id = stage_claim_home(guest_root(prefix), users)
            standby_home = standby_home_start(args, record, receipt['bundle_id'], prefix, users, standby_seed,
                                              {rel for rel, data in users_seed if data is not None})
        icons_start(args, record, receipt, prefix, users)   # after a warm phone's seed of its home is kept: the drawn icons are no part of it
        if not args.standby_claim:   # a warm phone gets them for the app that claims it
            questions_start(args, record, prefix, users, app)
        record['runner_heap_trim'] = release_free_heap()   # lab 2 t174: preparation is over; give the freed heap back
        if args.relaunch_requests:
            # canon4.8 P77: the seeded application home, for state_from hybrids (lab bisects) and the record
            copy_users_seed(run, users_seed)
        # D162/D164 diagnostics and the D166/D167/D170/D171/D172/D174/D179 kill switches belong to darlingserver, which inherits this runner's environment.
        # Installed launches forward diagnostic switches through the existing child-env channel.
        for knob in ('DARLING_EXPORT_STALE_RETIRE', 'DARLING_EXPORT_REFUSAL_LOG', 'DARLINGSERVER_TASK_POLICY_GET', 'DARLINGSERVER_REMAP_FIXED', 'DARLINGSERVER_MUTEX_TRYLOCK', 'DARLINGSERVER_ARM_UNIFIED_STATE',
                     'DARLINGSERVER_PEER_RESET',   # lab 3 v72 D172
                     'DARLINGSERVER_RO_FILE_ENTRY_SNAPSHOT',   # lab 3 v79 D174
                     'DARLINGSERVER_PUSH_REPLY_DROP',   # lab 3 v80 D179
                     'DARLINGSERVER_STRICT',   # lab 3 v81 D183 (canon4.35)
                     'DARLINGSERVER_FATAL_BACKTRACE',   # D202: 1 = a server that dies writes its stack behind its last line
                     'DARLINGSERVER_MACH_EVENTLINK', 'DARLINGSERVER_SHARED_ANON_EXPORT',
                     'DARLINGSERVER_D190_LOG', 'DARLINGSERVER_D190_STALE_RETIRE'):   # lab 3 v81 D180, lab 2 t67 D185 (C178)
            value = fl_switch(knob, None)
            if value in ('0', '1'):
                os.environ[knob] = value
                record.setdefault('darlingserver_diagnostics', {})[knob] = value
        os.environ.pop('DARLINGSERVER_GUEST_ROOT', None)   # D355: guest uid 501/20 unless --guest-root (only it sets the variable)
        os.environ.update({'DARLINGSERVER_GUEST_ROOT': '1'} if args.guest_root else {})
        record['guest_ids'] = 'root' if args.guest_root else '501/20'
        record['gl_interpreter_forced'] = fl_switch('GLLLVM_NO_JIT', '0') == '1'
        _gen_state = dict(locals())   # go-device-worker r2: the loop is _generations(), resumable after a park
        _generations(_gen_state)
    except Exception as e:
        import traceback   # canon4.10 P103: where it failed, not only what
        record.update(status='blocked', error=repr(e), traceback=traceback.format_exc()[-6000:])
    finally:
        _runner_end(locals().get('_gen_state') or dict(locals()))   # go-device-worker r2: also the resumed runner's end
    return 1  # A successful process launch alone never qualifies the app UI.


if __name__ == '__main__':
    raise SystemExit(main())
