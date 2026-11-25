#!/usr/bin/env python3
"""frostline update (lab 4 t65, L4-0180): move to a fixed kit in one command, without a reinstall, and roll back.

During the private alpha we fix bugs daily. An operator (usually an agent) moves to the fixed kit with:

    frostline update --from ./frostline-kit-4.32.1.tar --sha256 HEX     # a path
    frostline update --from https://.../kit.tar --sha256 HEX            # a URL (--sha256 is REQUIRED here)
    frostline update --rollback                                        # back to the previous kit
    frostline update --list                                            # the kits on this box and which is active

The download, decrypt, seal and verify of Apple's iOS runtime (the ~12 minute part of a fresh `frostline setup`)
is version-independent, so it is never repeated: `update` reuses the sealed base layer already in ``$FROSTLINE_CACHE``
and only runs the kit-specific steps (validate and re-pin the kit, then ``derive`` when the kit's recipe changed).

Kits are unpacked *next to* the active kit (never over it). The active kit is ``<kits>/current`` (a symlink),
the one to move back to is ``<kits>/prev``; ``<kits>/prev2`` is kept for one more undo. At most two retired kits
are kept. ``--rollback`` walks ``current -> prev`` without touching any kit's files.

It works in both routes:

  installed   ``FROSTLINE_HOME`` is a root-owned kit (``/opt/frostline``, ``/etc/frostline/home`` names it). The kits
              live under ``$FROSTLINE_STATE/kits`` (the service user owns it); ``update`` switches the ``current``
              pointer there and, when it can write ``/etc/frostline/home``, re-points it atomically so the on-PATH
              ``frostline`` command follows. Everything else (runtime, apps, data) already lives in ``$FROSTLINE_STATE``
              and is reused, so the service user updates with only the ``env_keep`` the installer grants.
  lab tree    ``FROSTLINE_HOME`` is a user-owned sealed kit (e.g. ``~/c432``, run through a ``fl`` script). The kits
              live beside it under ``<home>/.frostline-kits``; the operator points their launcher at
              ``<home>/.frostline-kits/current/bin/frostline`` (``update`` prints the path).

Both .tar and .tar.zst kits are supported. No Frostline code hosts or distributes a kit URL; ``--from`` names wherever you put the tarball. No Apple file is
ever created here, and the runtime is never copied into a tarball.
"""
import argparse
import grp
import hashlib
import json
import os
import re
import shlex
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from frostline_commands.defaults import TEAM_CACHE_WARM_TIMEOUT_S  # noqa: E402
except ImportError:
    # A restore can interrupt the standalone updater's copy before both files match.
    TEAM_CACHE_WARM_TIMEOUT_S = None
try:   # canon4.34: install.sh also keeps a copy of this file outside the kit (/usr/local/lib/frostline), which has no config module
    import frostline_config as FC  # noqa: E402
except ImportError:
    FC = None

GIB = 1 << 30
VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._-]{0,63}$")
KIT_REQUIRED = ("./bin/frostline", "./stack/tools/frostline.py", "./stack/tools/frostline_derive.py",
                "./stack/KIT-FILES.json", "./stack/core.json")


class UpdateError(Exception):
    def __init__(self, message, next=None):
        super().__init__(message)
        self.next = next    # canon4.35: the command that helps, when it is not the default (frostline update --list)


# ------------------------------------------------------------------------------------------------ discovery

def resolve():
    """cfg.home / cfg.state / cfg.cache for the box this update runs on (the same resolver the rest of the CLI uses)."""
    if FC is None:
        raise UpdateError(*no_kit_reason())
    try:
        cfg = FC.resolve(export=False)
    except SystemExit as e:
        raise UpdateError(str(e))
    return cfg


def kits_root(cfg):
    if os.environ.get('FROSTLINE_KITS'):
        return Path(os.environ['FROSTLINE_KITS'])
    real = os.path.realpath(cfg.home)
    # run from the active `<kits>/current` symlink: the kits dir is the symlink's parent (a `*.kits` dir)
    if real and Path(real).parent.name.endswith('.kits'):
        return Path(real).parent
    # a user-owned kit keeps its siblings beside it (never over it); a root-owned installed kit keeps them in state
    try:
        writable = os.access(cfg.home, os.W_OK)
    except OSError:
        writable = False
    return (Path(real).parent / ('.' + Path(real).name + '.kits')) if writable else (cfg.state / 'kits')


def current_piece(fixture_pid=None):
    """the actively-running simulator processes: darlingserver, the booted mldr and the DisplayHost compositor.
    These are the ground truth for "a device is up": a killed chain parent (the harness supervisor) can leave a
    device running, so the session file alone is not enough (L4-0180)."""
    names = {b'darlingserver', b'DisplayHost', b'mldr'}
    if fixture_pid is not None:   # unit tests inject a fake /proc scan
        return fixture_pid
    out = []
    try:
        for pid in os.listdir('/proc'):
            if not pid.isdigit():
                continue
            try:
                comm = (Path('/proc') / pid / 'comm').read_bytes().strip()
            except OSError:
                continue
            if comm in names:
                out.append(int(pid))
    except OSError:
        pass
    return out


def session_files(cfg):
    root = cfg.state / 'frostline-agent'
    out = [root / 'session.json']
    try:
        out += sorted(p / 'session.json' for p in (root / 'devices').iterdir() if p.is_dir())
    except OSError:
        pass
    return out


def live_session(cfg):
    for p in session_files(cfg):
        try:
            s = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if s.get('state') not in ('ended', 'failed'):
            return p, s
    return None, None


def device_is_up(cfg, _processes=None):
    """refuse an update while anything could be torn down by it: a live session, or a device process its supervisor forgot."""
    if live_session(cfg)[0]:
        return True
    return bool(current_piece(_processes))


# ------------------------------------------------------------------------------------------------ kits

def read_version(kit):
    try:
        return json.loads((Path(kit) / 'stack/core.json').read_text()).get('version')
    except (OSError, ValueError):
        return None


def list_kits(cfg):
    root = kits_root(cfg)
    out = {'kits_root': str(root), 'current_home': str(cfg.home), 'current_version': read_version(cfg.home), 'current_release': kit_release(cfg.home),
           'active': None, 'prev': None, 'prev2': None, 'kits': []}
    for name in ('current', 'prev', 'prev2'):
        p = root / name
        if p.is_symlink():
            target = os.readlink(p)
            out[name] = target
    for k in sorted(root.glob('*')):
        if k.name in ('current', 'prev', 'prev2') or k.name.startswith('.'):
            continue
        if k.is_dir():
            out['kits'].append({'name': k.name, 'path': str(k), 'version': read_version(k), 'release': kit_release(k)})
    out['active'] = os.readlink(root / 'current') if (root / 'current').is_symlink() else None
    return out


# ------------------------------------------------------------------------------------------------ fetch + verify + unpack

def _tar_members(tar_path):
    try:
        with tarfile.open(tar_path) as t:
            return {m.name for m in t.getmembers()}
    except tarfile.TarError as e:
        raise UpdateError('not a readable kit tarball: %s' % e)


def sha256_file(path, bufsize=1 << 22):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        while b := f.read(bufsize):
            h.update(b)
    return h.hexdigest()


def fetch_tarball(source, sha256, work):
    """source -> a verified tarball path inside work. A URL REQUIRES --sha256; a mismatch is refused before anything is unpacked."""
    src = Path(source).expanduser()
    if source.startswith(('http://', 'https://')):
        if not sha256:
            raise UpdateError('--from URL requires --sha256 HEX (never unpack a kit we could not verify)')
        import urllib.error
        import urllib.request
        dest = work / ('kit-%s.tar' % sha256[:12])
        tmp = dest.with_name(dest.name + '.part')
        try:
            req = urllib.request.Request(source, headers={'User-Agent': 'frostline-update/1.0'})
            with urllib.request.urlopen(req, timeout=120) as r, open(tmp, 'wb') as f:
                while b := r.read(1 << 20):
                    f.write(b)
        except (urllib.error.URLError, OSError) as e:
            raise UpdateError('download failed: %s' % e)
        got = sha256_file(tmp)
        if got != sha256.lower():
            tmp.unlink(missing_ok=True)
            raise UpdateError('sha256 %s, expected %s (nothing was installed)' % (got, sha256.lower()))
        os.replace(tmp, dest)
        return dest
    if not src.is_file():
        raise UpdateError('no kit tarball at %s' % source)
    if sha256:
        got = sha256_file(src)
        if got != sha256.lower():
            raise UpdateError('sha256 %s, expected %s (nothing was installed)' % (got, sha256.lower()))
    return src


def unpack_zstd(archive, work):
    """Expand a verified zstd archive once, leaving tarfile's validation and extraction shared."""
    with archive.open('rb') as f:
        if f.read(4) != bytes.fromhex('28 b5 2f fd'):
            return archive
    dest = work / 'uncompressed.tar'
    try:
        with dest.open('wb') as f:
            subprocess.run(['zstd', '-dc', '--', str(archive.resolve())], stdout=f, stderr=subprocess.PIPE,
                           check=True, text=True)
    except FileNotFoundError as e:
        raise UpdateError('compressed kit needs zstd', next='sudo apt-get install -y zstd') from e
    except subprocess.CalledProcessError as e:
        raise UpdateError('could not decompress kit: %s' % e.stderr.strip()) from e
    return dest


def validate_kit(tar_path):
    """the same key files install.sh demands, plus a KIT-FILES.json that matches the tarball's own files (re-pin check)."""
    members = _tar_members(tar_path)
    missing = [m for m in KIT_REQUIRED if m not in members]
    if missing:
        raise UpdateError('this is not a Frostline kit tarball (missing %s)' % ', '.join(missing))
    try:
        with tarfile.open(tar_path) as t:
            kf = json.loads(t.extractfile('./stack/KIT-FILES.json').read())
    except (tarfile.TarError, KeyError, ValueError) as e:
        raise UpdateError('unreadable KIT-FILES.json: %s' % e)
    if not kf.get('content_sha256'):
        raise UpdateError('the kit has no content_sha256 (it was not sealed)')
    if not kf.get('version') and not read_version_from_tar(tar_path):
        raise UpdateError('the kit has no version (stack/core.json or KIT-FILES.json)')
    return kf


def read_version_from_tar(tar_path):
    try:
        with tarfile.open(tar_path) as t:
            return json.loads(t.extractfile('./stack/core.json').read()).get('version')
    except (tarfile.TarError, KeyError, ValueError):
        return None


def unpack(tar_path, dest):
    """unpack next to the current kit (dest is a sibling), never over an existing dir. No recursive chmod: the kit
    tarball already carries modes; we preserve ownership of the caller (never a hard-linked sealed layer)."""
    if dest.exists():
        raise UpdateError('%s already exists (refusing to unpack over it)' % dest)
    staging = dest.with_name('.%s.%d.staging' % (dest.name, os.getpid()))
    staging.mkdir(parents=True)
    try:
        with tarfile.open(tar_path) as t:
            t.extractall(staging, filter='data')
        os.replace(staging, dest)
    except BaseException:
        import shutil
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return dest


def verify_pin(kit_dir):
    """re-pin check (the same hash repin.py and the kit builder use): recompute stack/KIT-FILES.json from the unpacked
    files and refuse if it does not match the kit's own sealed content_sha256. This trusts nothing from the tarball."""
    kf_path = Path(kit_dir) / 'stack/KIT-FILES.json'
    try:
        kf = json.loads(kf_path.read_text())
    except (OSError, ValueError) as e:
        raise UpdateError('unreadable KIT-FILES.json after unpack: %s' % e)
    expected = kf.get('content_sha256')
    files = {}
    for p in sorted(Path(kit_dir).rglob('*')):
        if not p.is_file():
            continue
        rel = str(p.relative_to(kit_dir))
        if rel in ('stack/KIT-FILES.json', 'stack/core.json', 'KIT-MANIFEST.sha256'):
            continue
        files[rel] = sha256_file(p)
    content = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
    if expected and content != expected:
        raise UpdateError('the kit is not sealed: content_sha256 %s, computed %s (refusing to switch)'
                          % (expected, content))
    return {'content_sha256': content or expected, 'files': len(files)}


# ------------------------------------------------------------------------------------------------ kit-specific setup

def derive_for(kit, cfg, args):
    """run only the kit-specific step: re-derive this machine's launch inputs from the already-sealed runtime layer.
    This never downloads or re-seals the runtime. Returns the derive JSON, or {'skipped': ...} when up to date."""
    if args.no_derive:
        return {'skipped': '--no-derive'}
    recipe_sha = None
    try:
        recipe_sha = json.loads((Path(kit) / 'stack/core.json').read_text())['kit']['recipe_content_sha256']
    except (OSError, KeyError, ValueError):
        pass
    try:
        stale = recipe_sha and json.loads((cfg.state / 'machine.json').read_text()).get('kit_recipe_sha256') != recipe_sha
    except (OSError, ValueError):
        stale = True
    if not stale and not args.force_derive:
        return {'skipped': 'already derived'}
    env = dict(os.environ, FROSTLINE_HOME=str(kit), FROSTLINE_STATE=str(cfg.state),
               FROSTLINE_CACHE=str(cfg.cache), OS_ACTIVITY_MODE='disable')
    argv = [sys.executable, '-B', '-I', str(Path(kit) / 'stack/tools/frostline_derive.py')]
    if args.xctest_platform:
        argv += ['--xctest-platform', args.xctest_platform]
    p = subprocess.run(argv, env=env, capture_output=True, text=True)
    if p.returncode:
        raise UpdateError('derive failed: ' + (p.stderr or p.stdout)[-600:])
    try:
        return json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {'done': True, 'note': 'derive produced no JSON (returncode 0)'}


# ------------------------------------------------------------------------------------------------ pointer switch

def switch_pointer(cfg, new_dir, root):
    """atomically flip <root>/current -> new_dir, rotating the retired pointer into prev / prev2.

    On the first switch (no `current` yet) the kit we came from is ``FROSTLINE_HOME`` itself (a sealed ``~/c432`` or
    ``/opt/frostline``), so ``--rollback`` can always go back one step. Returns (old_current, old_prev)."""
    root.mkdir(parents=True, exist_ok=True)
    try:
        old_current = os.readlink(root / 'current') if (root / 'current').is_symlink() else str(cfg.home)
    except OSError:
        old_current = str(cfg.home)
    old_prev = os.readlink(root / 'prev') if (root / 'prev').is_symlink() else None
    if old_current:
        _atomic_symlink(root, 'prev', old_current)
    if old_prev:
        _atomic_symlink(root, 'prev2', old_prev)
    _atomic_symlink(root, 'current', str(new_dir))
    return old_current, old_prev


def _atomic_symlink(root, name, target):
    tmp = root / ('.' + name + '.tmp')
    if tmp.is_symlink() or tmp.exists():
        tmp.unlink()
    os.symlink(target, tmp)
    os.replace(tmp, root / name)


def prune(old_current, old_prev, cfg, root, new_dir):
    """keep at most two retired kits: prev and prev2. Any other kit dir in root is removed (never the three pointers)."""
    keep = {os.path.realpath(root / 'current')}
    for n in ('prev', 'prev2'):
        p = root / n
        if p.is_symlink():
            keep.add(os.path.realpath(p))
    import shutil
    for k in root.glob('*'):
        if k.name in ('current', 'prev', 'prev2') or k.name.startswith('.'):
            continue
        if k.is_dir() and os.path.realpath(k) not in keep and os.path.realpath(k) != os.path.realpath(new_dir):
            shutil.rmtree(k, ignore_errors=True)



# ------------------------------------------------------------------------------------------------ after the switch (canon4.34)

def gc_views(kit, cfg, args):
    """canon4.34 (alpha gate 2): drop cached resource views of kits older than the active one and the last N (frostline_views.py
    of the kit now active; it keeps pinned, mounted and recently used views). Never fails the update."""
    if getattr(args, 'no_gc', False):
        return {'skipped': '--no-gc'}
    env = dict(os.environ, FROSTLINE_HOME=str(kit), FROSTLINE_STATE=str(cfg.state), FROSTLINE_CACHE=str(cfg.cache))
    tool = Path(kit) / 'stack/tools/frostline_views.py'
    if not tool.is_file():
        return {'skipped': 'the kit has no view GC'}
    try:
        p = subprocess.run([sys.executable, '-B', '-I', str(tool)], env=env, capture_output=True, text=True, timeout=1800)
        out = json.loads(p.stdout)
        return {'removed': len(out.get('removed') or []), 'kept': len(out.get('kept') or []), 'errors': out.get('errors') or None,
                'seconds': out.get('seconds'), 'skipped': out.get('skipped')}
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return {'error': repr(e)[:200]}


# lab 3 v73 (MEASURED, PR #327): with view reuse, update -> first app is 29-37 s when the first launch builds the view and carries
# the shared cache itself, and 51-65 s through the background warm-up below (a full probe launch at idle CPU weight first). So
# update no longer waits by default; --warm still does (useful after a core change, when the cache has to be rebuilt anyway).
WARM_DEFAULT = 'not by default: the first launch builds the resource view and carries the shared cache; --warm waits for the background warm-up instead'


def warm_up(kit, cfg, args, say=None):
    """canon4.34 (lab 3 v72 L3-0376): start the background job `frostline setup` starts on a set-up state (`_cache-kick`: it
    builds the new kit's resource view and carries, or rebuilds, the shared cache, then launches Settings once) and wait for
    it, so the user's first `up` after an update is a normal cached launch (MEASURED lab 3 v72: job 79-109 s, then the first
    app 16.1-16.4 s; without the wait the first app took 58-81 s). --no-warm skips it; FROSTLINE_UPDATE_WARM_S bounds the wait."""
    if not getattr(args, 'warm', False):
        return {'skipped': WARM_DEFAULT}
    t0 = time.time()
    try:
        machine = json.loads((cfg.state / 'machine.json').read_text())
        app = Path(machine['runtime_base']['path']) / 'RuntimeRoot/Applications/Preferences.app'
    except (OSError, ValueError, KeyError):
        return {'skipped': 'no derived runtime'}
    if not (app / 'Info.plist').is_file():
        return {'skipped': 'no Settings app in the runtime'}
    env = dict(os.environ, FROSTLINE_HOME=str(kit), FROSTLINE_STATE=str(cfg.state), FROSTLINE_CACHE=str(cfg.cache),
               FROSTLINE_OUTPUT='json', OS_ACTIVITY_MODE='disable')
    try:
        p = subprocess.run([sys.executable, '-B', str(Path(kit) / 'stack/tools/frostline.py'), '_cache-kick', '--app', str(app)],
                           env=env, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
        kick = json.loads(p.stdout.strip().splitlines()[-1])
    except (OSError, ValueError, IndexError, subprocess.SubprocessError) as e:
        return {'error': 'kick: %r' % (e,)}
    record = cfg.state / 'frostline-agent/bgcache.json'
    limit = float(os.environ.get('FROSTLINE_UPDATE_WARM_S', 900))
    last = 0
    while time.time() - t0 < limit:
        try:
            d = json.loads(record.read_text())
        except (OSError, ValueError):
            d = {}
        if d.get('state') in ('done', 'failed') and (d.get('started') or 0) > t0 - 5:
            dc = (d.get('result') or {}).get('dyld_cache') or {}
            return {'state': d.get('state'), 'seconds': round(time.time() - t0, 1), 'dyld_cache': dc.get('state'),
                    'carry': (dc.get('carry') or {}).get('state') if isinstance(dc.get('carry'), dict) else dc.get('carry'),
                    'kick': kick.get('shared_cache')}
        if say and time.time() - last >= 15:
            say('warming up the new kit (resource view, shared cache, one Settings launch): %d s' % (time.time() - t0))
            last = time.time()
        time.sleep(3)
    return {'state': 'still running', 'seconds': round(time.time() - t0, 1), 'kick': kick.get('shared_cache'),
            'note': 'the warm-up goes on in the background; the first launch may be slower until it ends'}


def _say(args):
    if getattr(args, 'quiet', False):
        return None
    return lambda line: print('frostline update: ' + line, file=sys.stderr, flush=True)

# ------------------------------------------------------------------------------------------------ commands

def cmd_update(args, cfg):
    t0 = time.monotonic()
    if device_is_up(cfg):
        raise UpdateError('a device is up; run `frostline down` first, then update again')
    root = kits_root(cfg)
    work = Path(tempfile.mkdtemp(prefix='.frostline-update-', dir=str(cfg.state)))
    try:
        archive = fetch_tarball(args.src, args.sha256, work)
        tar_path = unpack_zstd(archive, work)
        kf = validate_kit(tar_path)
        newver = kf.get('version') or read_version_from_tar(tar_path)
        oldver = read_version(cfg.home) or 'unknown'
        oldpin = None
        try:
            oldpin = json.loads((Path(cfg.home) / 'stack/KIT-FILES.json').read_text()).get('content_sha256')
        except (OSError, ValueError, KeyError):
            pass
        if args.only_tarball:
            return {'ok': True, 'tarball': str(archive), 'sha256': sha256_file(archive) if args.verbose else None,
                    'version': newver, 'content_sha256': kf.get('content_sha256'), 'from_version': oldver}
        dest = root / ('%s-%s' % (newver, kf['content_sha256'][:10]))
        try:
            unpack(tar_path, dest)
            pin = verify_pin(dest)
        except UpdateError:
            import shutil
            shutil.rmtree(dest, ignore_errors=True)
            raise
        derive = derive_for(dest, cfg, args)
        old_cur, old_prev = switch_pointer(cfg, dest, root)
        prune(old_cur, old_prev, cfg, root, dest)
        _point_etc_home(dest)
        switched_s = round(time.monotonic() - t0, 1)
        views = gc_views(dest, cfg, args)          # canon4.34: alpha gate 2
        warm = warm_up(dest, cfg, args, _say(args))   # canon4.34: lab 3 v72's hook (resource view + shared cache carry)
        out = {'ok': True, 'cmd': 'update', 'from': oldver, 'to': newver, 'kit': str(dest),
               'from_recipe': oldpin[:10] if oldpin else None, 'to_recipe': str(pin['content_sha256'])[:10],
               'active': str(root / 'current'), 'state': str(cfg.state), 'cache': str(cfg.cache),
               'pin': pin, 'rollback_to': str(root / 'prev') if (root / 'prev').is_symlink() else None,
               'derive': derive, 'switched_s': switched_s, 'views_gc': views, 'warm_up': warm,
               'seconds': round(time.monotonic() - t0, 1),
               'launcher': '%s/bin/frostline' % dest,
               'next': 'frostline up NAME   (frostline apps lists what is installed)' + ('' if (warm or {}).get('state') == 'done' else
                                                    '   (the first launch builds the new resource view: about 30 s)')}
        return out
    finally:
        import shutil
        shutil.rmtree(work, ignore_errors=True)


def _point_etc_home(new_dir):
    """installed route: re-point /etc/frostline/home (and keep state/user) so the on-PATH `frostline` follows the switch.
    Writable only as root; the service user leaves it alone and the launcher (or the operator) points at <kits>/current."""
    try:
        etc = Path('/etc/frostline')
        if not etc.is_dir():
            return
        home = etc / 'home'
        if os.access(home, os.W_OK):
            tmp = etc / ('.home.%d.tmp' % os.getpid())
            tmp.write_text(str(new_dir) + '\n')
            os.replace(tmp, home)
    except OSError:
        pass


def cmd_rollback(args, cfg):
    t0 = time.monotonic()
    root = kits_root(cfg)
    if not (root / 'prev').is_symlink():
        raise UpdateError('nothing to roll back to (only one kit here, or none retired)')
    if device_is_up(cfg):
        raise UpdateError('a device is up; run `frostline down` first, then rollback')
    prev = os.readlink(root / 'prev')
    prev2 = os.readlink(root / 'prev2') if (root / 'prev2').is_symlink() else None
    cur = os.readlink(root / 'current') if (root / 'current').is_symlink() else None
    _atomic_symlink(root, 'current', prev)
    if cur:
        _atomic_symlink(root, 'prev', cur)
    if prev2:
        _atomic_symlink(root, 'prev2', prev2)
    target = os.path.realpath(root / 'current')
    derive = derive_for(target, cfg, args) if not args.no_derive else {'skipped': '--no-derive'}
    _point_etc_home(target)
    switched_s = round(time.monotonic() - t0, 1)
    views = gc_views(target, cfg, args)
    warm = warm_up(target, cfg, args, _say(args))
    return {'ok': True, 'cmd': 'rollback', 'rolled_back_to': read_version(target),
            'prev_now': cur, 'active': str(root / 'current'), 'derive': derive, 'switched_s': switched_s,
            'views_gc': views, 'warm_up': warm, 'seconds': round(time.monotonic() - t0, 1)}


def cmd_list(args, cfg):
    return {'ok': True, 'cmd': 'list', **list_kits(cfg)}



# ------------------------------------------------------------------------------------------------ installed route (canon4.34)
#
# On an installed box the kit is root-owned (/opt/frostline: /etc/frostline/home), the service user's only root rules name
# files under it (the mount helper, killrun) and the `frostline` wrapper runs it. A kit unpacked anywhere else can launch
# nothing (MEASURED lab 4 t65: "--stable-simulator-root needs the generation view": the mount helper is not elevated there).
# So on that route `update` runs as the admin and hands the switch to the new kit's own installer, the upgrade in place canon
# uses every round (stop the service user's manager, old kit to /opt/frostline.prev, unpack, keep the state, setup reuses the
# runtime and rebuilds only what changed), with --keep-prev so the old kit stays for --rollback. install.sh copies this file to
# /usr/local/lib/frostline and the wrapper sends `update` there, so it works from whichever kit is active.

SUDO = next((s for s in ('/usr/bin/sudo', '/bin/sudo', '/usr/local/bin/sudo') if os.access(s, os.X_OK)), '/usr/bin/sudo')


def _etc_home_kit():
    """(path, why-not) for /etc/frostline/home: the kit it names whatever the caller (None when there is no usable one)"""
    try:
        home = Path(Path('/etc/frostline/home').read_text().strip())
    except (OSError, ValueError):
        return None, 'no /etc/frostline/home'
    try:
        st = os.stat(home)
    except OSError:
        return None, '/etc/frostline/home names %s, which does not exist' % home
    if st.st_uid != 0 or not (home / 'stack/KIT-FILES.json').is_file():
        return None, '/etc/frostline/home names %s, which is not a root-owned installed kit' % home
    return home, None


def no_kit_reason():
    """lab 4 t86 (first-run polish): say why there is nothing to update here and what to run instead (message, next)"""
    home, why = _etc_home_kit()
    env_home = os.environ.get('FROSTLINE_HOME')
    if home is not None and env_home and os.path.realpath(env_home) != os.path.realpath(home):
        return ('FROSTLINE_HOME=%s selects a lab tree, not the installed kit at %s; this updater only moves the installed kit'
                % (env_home, home),
                'unset FROSTLINE_HOME and run `frostline update` (installed kit), or `%s/bin/frostline update --from ...` '
                '(the lab tree)' % env_home)
    if home is None:
        return ('no installed Frostline kit on this box (%s)' % why,
                'install one with install-canon<version>.sh, or run a kit\'s own `<kit>/bin/frostline update --from ...`')
    return ('no Frostline kit here', 'frostline update --list')


def installed_home():
    """the root-owned installed kit (from /etc/frostline/home), or None on a lab tree."""
    try:
        home = Path(Path('/etc/frostline/home').read_text().strip())
        st = os.stat(home)
    except (OSError, ValueError):
        return None
    if st.st_uid != 0 or not (home / 'stack/KIT-FILES.json').is_file():
        return None
    env_home = os.environ.get('FROSTLINE_HOME')   # a lab tree on the same box (FROSTLINE_HOME=~/c432) keeps the side-by-side switch
    if env_home and os.path.realpath(env_home) != os.path.realpath(home):
        return None
    return home


def _etc(name, default):
    try:
        return Path('/etc/frostline/' + name).read_text().strip() or default
    except OSError:
        return default


RELEASE_RE = r'canon(\d+\.\d+(?:\.\d+){0,2})'   # 4.37.6.1: a fast-lane point release has four parts (it read as 4.37.6)


def kit_release(home):
    """lab 4 L4-0189 (dogfood 4.34 #9): 'canon 4.34' for the kit at HOME, or None (as frostline_config.kit_release; this file runs
    outside the kit, from /usr/local/lib/frostline, so it carries its own reader for KIT-FILES.json/core.json)."""
    for rel, key in (('stack/KIT-FILES.json', 'release'), ('stack/core.json', 'release')):
        try:
            m = re.search(RELEASE_RE, str(json.loads((Path(home) / rel).read_text()).get(key) or ''))
        except (OSError, ValueError, AttributeError):
            m = None
        if m:
            return 'canon ' + m.group(1)
    return None


def _kit_label(home):
    """the kit as users know it: its release name ("canon 4.35", KIT-FILES.json from canon4.35 on), else the kit format
    version, then the first 12 hex of its sealed content."""
    try:
        kf = json.loads((Path(home) / 'stack/KIT-FILES.json').read_text())
        return '%s (kit %s, format %s)' % (kit_release(home) or kf.get('version') or read_version(home) or '?',
                                           (kf.get('content_sha256') or '?')[:12], kf.get('version') or read_version(home) or '?')
    except (OSError, ValueError):
        return None


def _kit_sha(home):
    try:
        return json.loads((Path(home) / 'stack/KIT-FILES.json').read_text()).get('content_sha256') or None
    except (OSError, ValueError, AttributeError):
        return None


# canon4.35 (DOGFOOD-4.34 row 15): `update` hands the switch to the new kit's install.sh with --keep-prev, which kits from
# before the alpha release do not know (they fail with "unknown option --keep-prev" after the download). Checked up front.
OLD_KIT_NEXT = 'frostline update --list   (you stay on the active kit; update to a kit from the alpha release or newer)'
CACHE_WARM_FAILED = 4  # install.sh confirmed restoration after a failed team warm-up


def installer_supports_keep_prev(inst):
    return b'--keep-prev' in (inst or b'')


def _tar_kit_label(kf):
    return '%s (%s)' % (kf.get('release') or kf.get('version') or '?', (kf.get('content_sha256') or '?')[:12])


def _root(argv, interactive, *, warm: dict | None = None, recovery: dict | None = None):
    command = [SUDO] + ([] if interactive else ['-n']) + argv
    stdin = None if interactive else subprocess.DEVNULL
    if warm is None and recovery is None:
        return subprocess.run(command, stdout=sys.stderr, stderr=sys.stderr, stdin=stdin).returncode
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=sys.stderr, stdin=stdin, text=True) as child:
        assert child.stdout is not None
        try:
            for line in child.stdout:
                tag, _, payload = line.partition(' ')
                if tag not in ('frostline-update-warm', 'frostline-update-recovery'):
                    print(line, file=sys.stderr, end='', flush=True)
                    continue
                try:
                    result = json.loads(payload)
                except ValueError:
                    continue
                if not isinstance(result, dict):
                    continue
                if (tag == 'frostline-update-warm' and warm is not None
                        and result.get('ok') is True and result.get('dyld_cache') == 'admitted'):
                    warm.clear()
                    warm.update(result)
                elif (tag == 'frostline-update-recovery' and recovery is not None
                      and result.get('state') == 'kept' and isinstance(result.get('kit'), str)):
                    recovery.update(state='kept', kit=result['kit'])
        except KeyboardInterrupt:
            try:
                child.send_signal(signal.SIGINT)
            except PermissionError:
                pass  # sudo's foreground group may already have received SIGINT
            output, _ = child.communicate()
            print(output, file=sys.stderr, end='', flush=True)
            return 130
        return child.wait()


def _as_service(home, args, interactive, capture=True):
    svc = _etc('user', 'frostline')
    # REVIEW-1430 r2: the sudo rules name the kit directories, never the PREFIX link: run the resolved kit's command
    argv = [SUDO] + ([] if interactive else ['-n']) + ['-u', svc, '-H', os.path.join(os.path.realpath(home), 'bin/frostline')] + list(args)
    env = dict(os.environ, FROSTLINE_OUTPUT='json')
    if capture:
        p = subprocess.run(argv, capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL)
        try:
            return json.loads(p.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return {'ok': False, 'rc': p.returncode, 'stderr': p.stderr[-400:]}
    return subprocess.run(argv, stdout=sys.stderr, stderr=sys.stderr, env=dict(os.environ, FROSTLINE_OUTPUT='human')).returncode


# review 16 (lab 5 r24): the guard units live in /etc/systemd/system, outside the kit directories, so a rollback swaps the
# kit but not them. After a rollback to a kit that does not support the guard they must go (an enabled timer calling a
# helper that cannot serve it), and after one that does, they are enabled and the guard runs once now.
GUARD_UNIT_FILES = ('frostline-forward-guard.service', 'frostline-forward-guard-monitor.service',
                    'frostline-forward-guard-refresh.service', 'frostline-forward-guard.timer')
GUARD_UNIT_DIR = '/etc/systemd/system'
NFT = next((p for p in ('/usr/sbin/nft', '/usr/bin/nft') if os.access(p, os.X_OK)), 'nft')


def kit_supports_guard(home):
    """True when this kit's mount helper has the forward-guard verb (the same check install.sh makes)"""
    try:
        return 'forward-guard' in (Path(home) / 'stack' / 'tools' / 'frostline_mount.py').read_text(errors='replace')
    except OSError:
        return False


def guard_units_reconcile(home, interactive):
    """the units of the kit now active, or None-facts when there is nothing to do: {'action','units','detail'|'table'}.
    Review 16/17: the live-forward check and the table removal run through the kit's own maintenance verbs, which take
    the supervisor's activation lock; a live forward, an inspection failure or an unreadable helper REFUSES the unit
    removal (a running box never loses its guard and monitor)."""
    present = [n for n in GUARD_UNIT_FILES if (Path(GUARD_UNIT_DIR) / n).exists()]
    if kit_supports_guard(home):
        if not present:
            return {'action': 'none', 'units': [], 'detail': 'this kit supports the guard but its units are not installed; run its installer'}
        _root(['systemctl', 'enable', '--now', 'frostline-forward-guard.service', 'frostline-forward-guard-monitor.service',
               'frostline-forward-guard.timer'], interactive)
        _root(['systemctl', 'start', 'frostline-forward-guard-refresh.service'], interactive)   # once: the guard is on now, not at the next elapse
        return {'action': 'ensured', 'units': present}
    if not present:
        return {'action': 'none', 'units': [], 'detail': 'no guard units installed and this kit does not support them'}
    check = guard_maintenance(home, remove=True)
    if check.get('error') or check.get('fwd_rules'):
        return {'action': 'kept', 'units': present, 'detail': 'a live forward or an unreadable guard table: units kept',
                **{k: check[k] for k in ('error', 'fwd_rules') if check.get(k) is not None}}
    for name in GUARD_UNIT_FILES:
        _root(['systemctl', 'disable', '--now', name], interactive)
        try:
            (Path(GUARD_UNIT_DIR) / name).unlink()
        except OSError:
            pass
    _root(['systemctl', 'daemon-reload'], interactive)
    return {'action': 'removed', 'units': present, 'table': 'dropped' if check.get('removed') else None}


def guard_maintenance(home, remove=False):
    """the kit's own forward-guard --inspect/--remove (root, under the supervisor's lock); {} when the helper does not
    answer"""
    helper = Path(home) / 'stack' / 'tools' / 'frostline_mount.py'
    if not helper.is_file():
        return {'error': 'this kit has no guard helper'}
    argv = [SUDO, '-n', '/usr/bin/python3', '-I', '-B', str(helper),
            'forward-guard', '--remove' if remove else '--inspect']
    p = subprocess.run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    try:
        return json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {'error': 'the guard helper did not answer (rc=%d)' % p.returncode}


def _stop_bg_job(svc, interactive):
    """canon4.34: stop the background shared-cache job before a kit swap: it runs outside the service user's systemd manager, so
    stopping the manager left it holding the background lock with the old kit's code (MEASURED: the new kit's cache never built and
    launches ran 65-75 s beside its reorder passes). Only the PID in its own holder file, checked to be that job and that user."""
    state = _etc('state', '/var/lib/frostline')
    holder = state + '/frostline-agent/bgcache.holder'
    # no existence check here: this runs as the admin, who cannot see into the service user's 0700 state (review of N1); the
    # root snippet exits 0 when there is nothing to stop
    # canon4.35.2 (review): as install.sh: the holder is read without following a link and the job is signalled through a pidfd
    # opened before its identity check, never a bare PID that could be reused after the check
    return _root(['python3', '-I', '-c', STOP_BG_PY, holder, svc], interactive)


STOP_BG_PY = r"""
import contextlib, fcntl, json, os, pwd, select, signal, stat, sys
holder, svc = sys.argv[1:3]
keep_kit = sys.argv[3] if len(sys.argv) > 3 else ""
KEPT = -1
try:
    dfd = os.open(os.path.dirname(holder), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
except Exception as e:
    print("nothing to stop (%s)" % e.__class__.__name__); sys.exit(0)


def stop_holder():
    # Stop the cache job named in the holder file: its pid, None when there is nothing of the service user to stop, KEPT for the staged kit.
    try:
        fd = os.open(os.path.basename(holder), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            print("holder is not a regular file: left alone"); return None
        pid = int(json.loads(os.read(fd, 65536) or b"{}").get("pid") or 0)
        if not 1 < pid < 1 << 22:
            return None
        pfd = os.pidfd_open(pid)
    except Exception as e:
        print("nothing to stop (%s)" % e.__class__.__name__); return None
    try:
        uid = os.stat("/proc/%d" % pid).st_uid
        argv = open("/proc/%d/cmdline" % pid, "rb").read().split(b"\0")
    except OSError:
        return None
    if uid != pwd.getpwnam(svc).pw_uid or b"_cache-build" not in argv or not any(x.endswith(b"frostline.py") for x in argv):
        print("pid %d is not a cache job of the service user: left alone" % pid); return None
    if keep_kit and os.fsencode(os.path.join(keep_kit, "stack/tools/frostline.py")) in argv:
        print("kept pid %d for cache admission on retry" % pid); return KEPT
    with contextlib.suppress(ProcessLookupError):
        signal.pidfd_send_signal(pfd, signal.SIGTERM)
        # Foreground launches can freeze the worker. Let it receive SIGTERM.
        signal.pidfd_send_signal(pfd, signal.SIGCONT)
    poll = select.poll()
    poll.register(pfd, select.POLLIN)
    if not poll.poll(10000):
        with contextlib.suppress(ProcessLookupError):
            signal.pidfd_send_signal(pfd, signal.SIGKILL)
        if not poll.poll(5000):
            sys.exit("the old shared-cache worker did not exit after SIGTERM and SIGKILL")
    return pid


pid = stop_holder()
if pid is None or pid == KEPT:
    sys.exit(0)

# The path remains in place: removing a flock file can create two independent locks.
try:
    lock = os.open("bgcache.lock", os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
except FileNotFoundError:
    lock = None
if lock is not None:
    if not stat.S_ISREG(os.fstat(lock).st_mode):
        sys.exit("the shared-cache lock is not a regular file")
    for attempt in range(3):
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            # The old kit can start another worker between the first one dying and our flock: stop that one too, up to twice.
            if attempt == 2 or stop_holder() in (None, KEPT):
                sys.exit("another shared-cache worker acquired the lock during reconciliation")
for name in ("bgcache.holder", "bgcache.starting", "bgcache.want"):
    with contextlib.suppress(FileNotFoundError):
        os.unlink(name, dir_fd=dfd)
# A completed receipt for the staged kit is still useful on retry, even if an old worker owned the lock.
record_kit = None
with contextlib.suppress(OSError, ValueError, AttributeError):
    with os.fdopen(os.open("bgcache.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd), "rb") as record:
        if stat.S_ISREG(os.fstat(record.fileno()).st_mode):
            record_kit = json.loads(record.read(1 << 20)).get("kit")
if not keep_kit or record_kit != keep_kit:
    with contextlib.suppress(FileNotFoundError):
        os.unlink("bgcache.json", dir_fd=dfd)
print("stopped pid %d and released the shared-cache lock" % pid)
"""


def _warm_installed(home, since, args, interactive):
    if not getattr(args, 'warm', False):
        return {'skipped': WARM_DEFAULT}
    if not args.quiet:
        print('frostline update: checking the shared cache for the active kit ...', file=sys.stderr, flush=True)
    return _as_service(home, ['_warm-wait', '--since', '%.0f' % since, '--timeout', os.environ.get('FROSTLINE_UPDATE_WARM_S', '900')],
                       interactive)


def previous_kit(home: str | Path) -> tuple[Path, bool]:
    """(prev, versioned): the kit to roll back to. Versioned (root ruling 9: PREFIX is a link into PREFIX-kits) it is
    PREFIX-kits/prev; an unversioned install keeps PREFIX.prev."""
    home = Path(home)
    if home.is_symlink():
        return Path(str(home) + '-kits') / 'prev', True
    return Path(str(home) + '.prev'), False


def _recover_team_update(home: str | Path, interactive: bool, recovery: dict | None) -> None:
    kits = Path(f'{home}-kits')
    journal = kits / '.update-pending.json'
    if not os.path.lexists(journal):
        return
    try:
        info = kits.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError('the kit directory is not protected')
        with os.fdopen(os.open(journal, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                raise ValueError('the journal is not a protected regular file')
            candidate = json.load(stream)['candidate']
        if not isinstance(candidate, str) or not re.fullmatch(r'[A-Za-z0-9._-]+', candidate) or candidate in ('.', '..'):
            raise ValueError('the journal names an invalid candidate kit')
        kit = kits / candidate
        info = kit.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError('the candidate kit directory is not protected')
        installer = kit / 'install/install.sh'
    except FileNotFoundError:
        # Another update may have cleared its journal after our first check.
        if not os.path.lexists(journal):
            return
        raise UpdateError('an interrupted team update could not be recovered: candidate kit missing') from None
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise UpdateError(f'an interrupted team update could not be recovered: {error}') from error
    if _root(['bash', str(installer), '--recover-team-update', '--prefix', str(home)], interactive, recovery=recovery):
        raise UpdateError('an interrupted team update could not be recovered (see installer output)')


def installed_update(a, home, *, recovery: dict | None = None):
    t0 = time.time()
    interactive = sys.stdin.isatty()
    prev, versioned = previous_kit(home)
    if getattr(a, 'lab_validation', False) and (not a.rollback or a.list or not versioned):
        raise UpdateError('--lab-validation requires a versioned installed rollback')
    if a.list:
        return {'ok': True, 'cmd': 'list', 'route': 'installed', 'active': str(home), 'active_kit': _kit_label(home),
                'prev': str(prev) if prev.is_dir() else None, 'prev_kit': _kit_label(prev) if prev.is_dir() else None}
    try:
        grp.getgrnam('frostline-users')
    except KeyError:
        team = False
    else:
        team = True
    if team and getattr(a, 'no_warm', False):
        raise UpdateError('team updates require a warm shared cache: run without --no-warm')
    timeout = getattr(a, 'warm_timeout', None)
    if timeout is not None and (not team or not a.src or a.rollback):
        raise UpdateError('--warm-timeout requires a team kit update')
    timeout_args = ['--warm-timeout', str(timeout)] if timeout is not None else []
    if a.rollback and a.src:
        raise UpdateError('--rollback and --from are mutually exclusive')
    _recover_team_update(home, interactive, recovery)
    prev, versioned = previous_kit(home)
    if a.rollback:
        if not (prev / 'stack/KIT-FILES.json').is_file():
            raise UpdateError('nothing to roll back to (%s is missing)' % prev)
        frm, to = _kit_label(home), _kit_label(prev)
        if versioned:
            # REVIEW-1430 F4: the active kit's installer re-activates the previous kit's directory (no unpack): it writes the
            # sudo rules for the kits in use, flips PREFIX, prunes what nothing uses and rewrites the rules again. Running
            # devices keep their kit; the service user's manager is not stopped.
            target = os.path.realpath(prev)
            argv = ['bash', os.path.join(os.path.realpath(home), 'install/install.sh'), '--yes', '--kit', target, '--keep-prev',
                    '--prefix', str(home)]
            if getattr(a, 'no_warm', False):
                argv.append('--no-prewarm')
            if getattr(a, 'lab_validation', False):
                argv.append('--lab-validation')
            if _root(argv, interactive):
                if _kit_label(home) == to:
                    raise UpdateError('the rollback kit is active, but setup did not finish (see above)', next='frostline doctor --host')
                raise UpdateError(f'rollback could not re-activate {target} (see installer output)')
            warm = {'state': 'unverified'} if team else _warm_installed(home, t0, a, interactive)
            return {'ok': True, 'cmd': 'rollback', 'route': 'installed', 'from': frm, 'to': to, 'kit_dir': target,
                    'warm_up': warm, 'seconds': round(time.time() - t0, 1), 'prev_now': _kit_label(prev)}
        service = _etc('user', 'frostline')
        uid = subprocess.run(['id', '-u', service], capture_output=True, text=True).stdout.strip()
        marker = Path(_etc('state', '/var/lib/frostline')) / 'protected/readahead/.gen-last.json'
        swap = ('set -e; if test -f /etc/systemd/system/frostline-readahead.service; then '
                'systemctl stop frostline-readahead.service; fi; systemctl stop user@{u}.service; '
                'sudo -u {service} rm -f -- {marker}; '
                'mv "{h}" "{h}.rb.$$"; mv "{p}" "{h}"; mv "{h}.rb.$$" "{p}"; '
                'systemctl start user@{u}.service').format(u=uid, h=home, p=prev, service=shlex.quote(service),
                                                         marker=shlex.quote(str(marker)))
        _stop_bg_job(service, interactive)   # canon4.34: before the swap (install.sh does the same on update)
        if _root(['sh', '-c', swap], interactive):
            raise UpdateError('rollback could not swap %s and %s (see installer output)' % (home, prev))
        switched_s = round(time.time() - t0, 1)
        rc = _as_service(home, ['setup'], interactive, capture=False)   # derive for the kit now active (+ prewarm on a core change)
        if Path('/etc/systemd/system/frostline-readahead.service').is_file():
            replay = home / 'stack/tools/readahead.py'
            action = 'enable' if replay.is_file() and 'boot-replay' in replay.read_text() else 'disable'
            if _root(['systemctl', action, 'frostline-readahead.service'], interactive):
                raise UpdateError('cannot reconcile the runtime prefetch service after rollback')
        units = guard_units_reconcile(home, interactive)   # review 16 (lab 5 r24): the units match the kit now active
        warm = {'state': 'unverified'} if team else _warm_installed(home, t0, a, interactive)
        return {'ok': rc == 0, 'cmd': 'rollback', 'route': 'installed', 'from': frm, 'to': to, 'switched_s': switched_s,
                'setup_rc': rc, 'guard_units': units, 'warm_up': warm, 'seconds': round(time.time() - t0, 1), 'prev_now': _kit_label(prev)}
    if not a.src:
        raise UpdateError('frostline update --from <tarball> [--sha256 HEX]   (or --rollback / --list)')
    work = Path(tempfile.mkdtemp(prefix='frostline-update-', dir='/var/tmp'))
    try:
        os.chmod(work, 0o755)   # root's installer reads the tarball from here
        archive = fetch_tarball(a.src, a.sha256, work)
        tar_path = unpack_zstd(archive, work)
        kf = validate_kit(tar_path)
        with tarfile.open(tar_path) as t:
            try:
                inst = t.extractfile('./install/install.sh').read()
            except (KeyError, AttributeError):
                raise UpdateError('the kit carries no install/install.sh')
        if not installer_supports_keep_prev(inst):
            raise UpdateError('%s is older than the alpha release and can\'t be an update target (its installer cannot keep '
                              'the active kit for --rollback); nothing was changed' % _tar_kit_label(kf), next=OLD_KIT_NEXT)
        if team and b'warm_team_update()' not in inst:
            raise UpdateError('this kit cannot ensure a warm shared cache on team updates',
                              next='choose a newer kit or use frostline update --rollback to restore the kept kit')
        (work / 'install.sh').write_bytes(inst)
        frm = _kit_label(home)
        same = bool(kf.get('content_sha256')) and kf.get('content_sha256') == _kit_sha(home)
        prev_before = _kit_label(prev) if (prev / 'stack/KIT-FILES.json').is_file() else None
        argv = ['bash', str(work / 'install.sh'), '--yes', '--kit', str(Path(tar_path).resolve()), '--keep-prev']
        if getattr(a, 'no_warm', False):
            # canon4.34: setup's prewarm (one Settings launch, once per kit (canon4.34 r8; was: when the core changed)) is kept by default on this route. It
            # seeds and saves LaunchServices' system store for the new kit: without it every launch that ends within ~20 s
            # re-seeds the store (MEASURED fresh VM, kit r4: Bluesky/NetNewsWire/CompatProbe/Mastodon 72-82 s each after an
            # update, lsd_system_store source=seed every time; the same apps 8.5-9 s on 4.33 with source=cache).
            argv.append('--no-prewarm')
        t1 = time.time()
        warm = {'state': 'unverified'} if team else None
        rc = _root(argv + timeout_args, interactive, warm=warm) if team else _root(argv, interactive)
        if team and rc == CACHE_WARM_FAILED:
            raise UpdateError('update not applied: cache warm failed')
        if rc:
            raise UpdateError(installer_failed_message(home, prev, frm, prev_before))
        install_s = round(time.time() - t1, 1)
        if warm is None:
            warm = _warm_installed(home, t1, a, interactive)
        has_prev = (prev / 'stack/KIT-FILES.json').is_file()
        out = {'ok': True, 'cmd': 'update', 'route': 'installed', 'from': frm, 'to': _kit_label(home),
               'content_sha256': (kf.get('content_sha256') or '')[:12], 'install_s': install_s, 'warm_up': warm,
               'seconds': round(time.time() - t0, 1), 'rollback_to': _kit_label(prev) if has_prev else None,
               'next': 'frostline up NAME   (frostline apps lists what is installed)' + ('   (frostline update --rollback goes back to the previous kit)'
                                                  if has_prev and not same else '')}
        if same:   # canon4.35 (DOGFOOD-4.34 row 14): the installer only re-checked the kit already active
            out.update(unchanged=True, message='already on this kit; nothing changed')
        return out
    finally:
        import shutil
        shutil.rmtree(work, ignore_errors=True)

def installer_failed_message(home, prev, frm, prev_before):
    """canon4.35 (DOGFOOD-4.34 row 15): name PREFIX.prev only when it exists and holds the kit we came from."""
    msg = 'the kit installer failed (see above)'
    now_prev = _kit_label(prev) if (Path(prev) / 'stack/KIT-FILES.json').is_file() else None
    if now_prev and now_prev != prev_before:
        return msg + '; the previous kit is in %s' % prev
    if frm and _kit_label(home) == frm:
        return msg + '; nothing was switched: %s is still the active kit' % frm
    return msg


# ------------------------------------------------------------------------------------------------ CLI

def main(argv=None, *, include_lab_validation: bool = True):
    if argv is None:
        argv = sys.argv[1:]
    if argv and argv[0] == 'update':   # also reachable as `python3 frostline_update.py update ...`
        argv = argv[1:]
    ap = argparse.ArgumentParser(prog='frostline update', description='Move to a fixed kit in one command (no reinstall), and roll back.')
    ap.add_argument('--from', dest='src', help='the kit tarball: a path or an https URL')
    ap.add_argument('--sha256', help='the tarball sha256 (REQUIRED for a URL; checks a path too when given)')
    if include_lab_validation:
        ap.add_argument('--lab-validation', action='store_true', help=argparse.SUPPRESS)
    ap.add_argument('--rollback', action='store_true', help='move back to the previous kit')
    ap.add_argument('--list', action='store_true', help='the kits on this box and which is active')
    ap.add_argument('--no-derive', action='store_true', help='switch without re-deriving (for a byte-identical kit)')
    ap.add_argument('--force-derive', action='store_true', help='re-derive even if the recipe did not change')
    ap.add_argument('--xctest-platform', help='with --derive: Xcode 26.6 iPhoneSimulator.platform/Developer copy')
    ap.add_argument('--warm', action='store_true', help='wait for the background warm-up after the switch (the default on team boxes)')
    warm_help = 'team update cache wait (1 to 7200 seconds'
    if TEAM_CACHE_WARM_TIMEOUT_S is not None:
        warm_help += f', default {TEAM_CACHE_WARM_TIMEOUT_S}'
    ap.add_argument('--warm-timeout', type=int, metavar='SECONDS', help=warm_help + ')')
    ap.add_argument('--no-warm', action='store_true', help='installed box: skip setup\'s prewarm launch after the switch (the first app then seeds LaunchServices and builds the view)')
    ap.add_argument('--no-gc', action='store_true', help='keep every cached resource view')
    ap.add_argument('--only-tarball', action='store_true', help=argparse.SUPPRESS)
    ap.add_argument('-v', '--verbose', action='store_true', help='show the tarball sha256')
    ap.add_argument('--json', action='store_true', help='accepted for symmetry with every other verb: the result is always one JSON object on stdout')
    ap.add_argument('-q', '--quiet', action='store_true')
    a = ap.parse_args(argv)
    if a.warm_timeout is not None and not 1 <= a.warm_timeout <= 7200:
        ap.error('--warm-timeout must be between 1 and 7200 seconds')
    recovery: dict = {}
    try:
        home = installed_home()
        if home is None and a.warm_timeout is not None:
            raise UpdateError('--warm-timeout requires an installed team box')
        if home is not None and os.geteuid() == 0:
            # lab 4 t86: `sudo frostline update` used to fall through to the lab-tree path and say "no Frostline kit here"
            admin = os.environ.get('SUDO_USER') or 'your admin account'
            public_args = [] if a.lab_validation else argv
            raise UpdateError('run `frostline update` as %s, without sudo: it asks for sudo itself for the steps that need '
                              'root, and runs the rest as the service user' % admin,
                              next='frostline update %s' % ' '.join(public_args) if public_args else 'frostline update --from <tarball>')
        if home is not None and os.geteuid() != 0:
            if _etc('user', 'frostline') == (os.environ.get('USER') or subprocess.run(['id', '-un'], capture_output=True, text=True).stdout.strip()):
                raise UpdateError('on an installed box run `frostline update` from your admin account: it needs sudo for %s' % home)
            res = installed_update(a, home, recovery=recovery)
            if recovery:
                res['recovery'] = recovery
            emit(res)
            return 0 if res.get('ok', True) else 1
        if a.lab_validation:
            raise UpdateError('--lab-validation requires a versioned installed rollback')
        cfg = resolve()
        if a.list:
            res = cmd_list(a, cfg)
        elif a.rollback:
            if a.src:
                raise UpdateError('--rollback and --from are mutually exclusive')
            res = cmd_rollback(a, cfg)
        elif a.src:
            res = cmd_update(a, cfg)
        else:
            res = list_kits(cfg)
            res.update(ok=True, cmd='update', empty=True,
                       next='frostline update --from <tarball> [--sha256 HEX]   (or --rollback / --list)')
        emit(res)
        return 0 if res.get('ok', True) else 1
    except UpdateError as e:
        emit({'ok': False, 'cmd': 'update', 'error': 'update-refused', 'message': str(e), 'recovery': recovery or None,
              'next': getattr(e, 'next', None) or ('frostline update --list' if 'device' not in str(e) else 'frostline down')})
        return 1


def emit(obj):
    out = {k: v for k, v in obj.items() if v is not None}
    print(json.dumps(out, sort_keys=True))


if __name__ == '__main__':
    sys.exit(main())
