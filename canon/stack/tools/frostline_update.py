#!/usr/bin/env python3
"""frostline update (lab 4 t65, L4-0180): move to a fixed kit in one command, without a reinstall, and roll back.

During the alpha we fix bugs daily. An operator (usually an agent) moves to the fixed kit with:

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

  installed   ``FROSTLINE_HOME`` is a root-owned kit (``/opt/frostline``, ``/etc/frostline/home`` names it). ``update`` runs as
              the account Frostline is installed for, asks sudo for the steps that need root (the kit switch is the new kit's
              own installer) and runs the rest as that account. Everything else (runtime, apps, data) already lives in the
              account's state and is reused.
  lab tree    ``FROSTLINE_HOME`` is a user-owned sealed kit (e.g. ``~/c432``, run through a ``fl`` script). The kits
              live beside it under ``<home>/.frostline-kits``; the operator points their launcher at
              ``<home>/.frostline-kits/current/bin/frostline`` (``update`` prints the path).

Both .tar and .tar.zst kits are supported. No Frostline code hosts or distributes a kit URL; ``--from`` names wherever you put the tarball. No Apple file is
ever created here, and the runtime is never copied into a tarball.
"""
import argparse
import codecs
import contextlib
import fcntl
import hashlib
import io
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
from collections.abc import Generator
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:   # canon4.34: install.sh also keeps a copy of this file outside the kit (/usr/local/lib/frostline), which has no config module
    import frostline_config as FC  # noqa: E402
except ImportError:
    FC = None

GIB = 1 << 30
VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._-]{0,63}$")
KIT_REQUIRED = ("./bin/frostline", "./stack/tools/frostline.py", "./stack/tools/frostline_derive.py",
                "./stack/KIT-FILES.json", "./stack/core.json")


def our_command(*words: object, program: str = 'frostline') -> str:
    """a next step: one command that runs as it stands (frostline_errors.Step does more; this file is installed alone and cannot ask it)"""
    return shlex.join([program, *map(str, words)])


def way_on(line: str) -> dict[str, Any]:
    """{next, hint} of a line that an installer or a doctor printed, `COMMAND   (words)`. A line that is no command by itself is words, and so is
    one that ends a phone or removes something at once. The installer is the new kit's, or the one before it: its sentences are not known here"""
    run, _, remark = line.partition('   (')
    try:
        words = shlex.split(run)
    except ValueError:   # an open quote
        words = []
    known = words[:1] == ['frostline'] or (words[:1] == ['sudo'] and words[1:2] and words[1] in ('frostline', 'bash', 'apt-get', 'apt', 'systemctl', 'loginctl', 'sysctl'))
    sentence = shlex.join(words) != run or any(w.endswith((',', '.', ':')) or re.fullmatch(r'[A-Z][A-Z_]*', w) for w in words)
    if not known or sentence or 'down' in words or ('gc' in words and '--yes' in words):
        return {'hint': line} if line else {}
    return {'next': run, **({'hint': remark.removesuffix(')')} if remark else {})}


class UpdateError(Exception):
    def __init__(self, message: str, next: str | None = None, said: bool = False, hint: str | None = None, ways: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.said = said    # the installer's last lines already say it to a person, the way back last: nothing goes under them
        self.next = next    # canon4.35: the command that helps, when it is not the default (frostline update --list)
        self.hint = hint    # the words beside it, for a person
        self.ways = ways    # further commands that help

    def step(self) -> dict[str, Any]:
        """next, hint and or, as the answer says them"""
        if not (self.next or self.hint):
            if 'device' not in str(self):
                return {'next': our_command('update', '--list')}
            return {'next': our_command('device', 'list'), 'hint': 'end your own phones, and let the others end theirs; then the same update again'}
        return {key: value for key, value in (('next', self.next), ('hint', self.hint), ('or', list(self.ways))) if value}


# ------------------------------------------------------------------------------------------------ discovery

def resolve():
    """cfg.home / cfg.state / cfg.cache for the box this update runs on (the same resolver the rest of the CLI uses)."""
    if FC is None:
        message, step = no_kit_reason()
        raise UpdateError(message, **step)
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
    """the actively-running simulator processes: darlingserver, the booted mldr and the DisplayHost compositor, and a device's
    supervisor (`frostline.py _supervise SID`). These are the ground truth for "a device is up": a killed chain parent can leave
    a device running, and a session still launching has a supervisor before it has a simulator (L4-0180)."""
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
                argv = [] if comm in names else (Path('/proc') / pid / 'cmdline').read_bytes().split(b'\0')
            except OSError:
                continue
            if comm in names or b'_supervise' in argv and any(x.endswith(b'/frostline.py') for x in argv):
                out.append(int(pid))
    except OSError:
        pass
    return out


def stop_free_standbys():
    """root 12-13: a free warm-pool standby (state `standby`, or `standby: true` while it boots) is nobody's device, and its supervisor holds the
    core unit, so an installer run beside it fails at the core's restart ("Job failed"). Each is ended by a down of its own session
    that leaves a standby claimed meanwhile alone (`--session S --only-unclaimed`; without --session it would stop any device)."""
    with contextlib.suppress(OSError):   # no installed front: nothing to ask
        for r in _as_account(None, ['device', 'list'], False).get('devices') or []:
            if (r.get('state') == 'standby' or r.get('standby') is True) and not r.get('internal') and r.get('device') and r.get('session'):
                _as_account(None, ['--device', r['device'], 'down', '--session', r['session'], '--only-unclaimed'], False)


def device_is_up(cfg, _processes=None):
    """refuse an update (and a rollback below the session store, root ruling 2) while anything could be torn down by it: a device
    process is running. The standalone updater has no way to the core's session store; the processes are the ground truth (L4-0180).
    A free standby is not a device: it is ended first (stop_free_standbys)."""
    if _processes is None and current_piece():
        stop_free_standbys()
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
            members = t.getmembers()
    except tarfile.TarError as e:
        raise UpdateError('not a readable kit tarball: %s' % e)
    # root unpacks the kit as it is: a device node or FIFO would be made as root, so a kit holds files, folders and links only
    odd = [m.name for m in members if not (m.isreg() or m.isdir() or m.issym() or m.islnk())]
    if odd:
        raise UpdateError('the kit has members that are not files, folders or links (%s); nothing was installed' % ', '.join(odd[:3]))
    return {m.name for m in members}


def sha256_file(path, bufsize=1 << 22):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        while b := f.read(bufsize):
            h.update(b)
    return h.hexdigest()


def _private_file(path: Path) -> io.BufferedWriter:
    """a new file only its owner can read or write (never an existing one, never through a link)"""
    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), 'wb')


def others_can_write(path: str, uid: int) -> str:
    """install.sh's others_can_write (test_update holds the two to one answer): the first of PATH (not followed) and its parents
    that an account other than root and UID can change, and who; '' when there is none. A sticky parent does not count for its
    write bits, and a link counts only for its owner."""
    import grp
    import pwd

    def name(u: int) -> str:
        try:
            return pwd.getpwuid(u).pw_name
        except KeyError:
            return f'uid {u}'

    def members(gid: int) -> set[int]:
        try:
            listed = grp.getgrgid(gid).gr_mem
        except KeyError:
            listed = []
        return {p.pw_uid for p in pwd.getpwall() if p.pw_gid == gid or p.pw_name in listed}

    trusted, p = {0, uid}, path
    while True:
        try:
            s = os.lstat(p)
            why = ''
            if s.st_uid not in trusted:
                why = 'belongs to ' + name(s.st_uid)
            elif stat.S_ISLNK(s.st_mode) or (p != path and s.st_mode & stat.S_ISVTX):
                pass
            elif s.st_mode & 0o002:
                why = 'can be written by every account'
            elif s.st_mode & 0o020:
                others = sorted(members(s.st_gid) - trusted)
                if others:
                    why = 'can be written by ' + ', '.join(map(name, others[:3]))
                elif 'system.posix_acl_access' in os.listxattr(p):
                    why = 'has an access list that lets more accounts write'
        except OSError:
            return f'{p} could not be checked'
        if why or p == '/':
            return why and f'{p} {why}'
        p = os.path.dirname(p)


def _copy_in(src: Path, dest: Path, pinned: bool, bufsize: int = 1 << 22) -> str:
    """copy one regular file (opened once, never through a link) to a new private file; returns the copy's sha256. Unless a hash
    pins it, a file that more accounts than root and this one can change (it or a folder above it) is refused before the copy."""
    try:
        fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as e:
        raise UpdateError('no kit tarball at %s (%s)' % (src, e.strerror)) from e
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise UpdateError('no kit tarball at %s (not a regular file)' % src)
    loose = '' if pinned else others_can_write(os.path.abspath(src), os.getuid()) or others_can_write(os.path.realpath(src), os.getuid())
    if loose:
        os.close(fd)
        raise UpdateError(f'{loose}: put the kit where only root or you can write, or pass --sha256 from SHA256SUMS')
    h = hashlib.sha256()
    with os.fdopen(fd, 'rb') as f:
        with _private_file(dest) as out:
            while b := f.read(bufsize):
                h.update(b)
                out.write(b)
    return h.hexdigest()


def fetch_tarball(source, sha256, work):
    """source -> (a verified tarball path inside work (a private folder of the caller's), its sha256): a URL is downloaded into
    it and a local file is copied into it, and only that copy is checked and read from then on. The sha256 is --sha256 when it
    was given (the copy matched it), else the one taken while copying. A URL REQUIRES --sha256; a mismatch is refused before
    anything is unpacked."""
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
            with urllib.request.urlopen(req, timeout=120) as r, _private_file(tmp) as f:
                while b := r.read(1 << 20):
                    f.write(b)
        except (urllib.error.URLError, OSError) as e:
            raise UpdateError('download failed: %s' % e)
        got = sha256_file(tmp)
        if got != sha256.lower():
            tmp.unlink(missing_ok=True)
            raise UpdateError('sha256 %s, expected %s (nothing was installed)' % (got, sha256.lower()))
        os.replace(tmp, dest)
        return dest, got
    dest = work / 'kit.tar'
    got = _copy_in(src, dest, pinned=bool(sha256))
    if sha256 and got != sha256.lower():
        dest.unlink(missing_ok=True)
        raise UpdateError('sha256 %s, expected %s (nothing was installed)' % (got, sha256.lower()))
    return dest, got


def unpack_zstd(archive, work):
    """Expand a verified zstd archive once, leaving tarfile's validation and extraction shared."""
    with archive.open('rb') as f:
        if f.read(4) != bytes.fromhex('28 b5 2f fd'):
            return archive
    dest = work / 'uncompressed.tar'
    try:
        with _private_file(dest) as f:
            subprocess.run(['zstd', '-dc', '--', str(archive.resolve())], stdout=f, stderr=subprocess.PIPE,
                           check=True, text=True)
    except FileNotFoundError as e:
        raise UpdateError('compressed kit needs zstd', next=our_command('apt-get', 'install', '-y', 'zstd', program='sudo')) from e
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
        if rel in ('stack/KIT-FILES.json', 'stack/core.json', 'stack/KIT-VERSION.json', 'KIT-MANIFEST.sha256'):   # kit_variant.py PIN_FILES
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
    """canon4.34 (alpha gate 2): drop cached resource views no installed kit uses (frostline_views.py of the kit now active; it
    keeps mounted and recently used views and the reuse donor). Never fails the update."""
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
        archive, archive_sha = fetch_tarball(args.src, args.sha256, work)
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
            return {'ok': True, 'tarball': str(archive), 'sha256': archive_sha if args.verbose else None,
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
               'next': our_command('app', 'list'), 'hint': START + ('' if (warm or {}).get('state') == 'done' else
                                                                '; the first launch builds the new resource view: about 30 s')}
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
        raise UpdateError('A rollback below this kit needs every session down first: run `frostline down --all`, then roll back.')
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
# files under it (the mount helper) and the `frostline` wrapper runs it. A kit unpacked anywhere else can launch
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


def no_kit_reason() -> tuple[str, dict[str, Any]]:
    """lab 4 t86 (first-run polish): say why there is nothing to update here and what to run instead (message, {next or hint})"""
    home, why = _etc_home_kit()
    env_home = os.environ.get('FROSTLINE_HOME')
    if home is not None and env_home and os.path.realpath(env_home) != os.path.realpath(home):
        return ('FROSTLINE_HOME=%s selects a lab tree, not the installed kit at %s; this updater only moves the installed kit'
                % (env_home, home),
                {'hint': 'unset FROSTLINE_HOME to update the installed kit; the update of the lab tree is that of its own bin/frostline'})
    if home is None:
        return ('no installed Frostline kit on this box (%s)' % why,
                {'hint': "install one with its install-canon script, or run the update of a kit's own bin/frostline"})
    return ('no Frostline kit here', {'next': our_command('update', '--list')})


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
OLD_KIT_HINT = 'you stay on the active kit; update to a kit from the alpha release or newer'
START = 'up starts one of these names'


def installer_supports_keep_prev(inst):
    return b'--keep-prev' in (inst or b'')


def _tar_kit_label(kf):
    return '%s (%s)' % (kf.get('release') or kf.get('version') or '?', (kf.get('content_sha256') or '?')[:12])


# Root installs from its own copy of the kit archive: the one this account checked is copied (no more than the size checked)
# into a folder of root's, compared with the archive's sha256 (--sha256 when it was given, else the hash taken while this account
# copied the archive in, before any check read it), decompressed there, and the installer root runs is the copy's own
# install/install.sh, given that same copy as --kit. One pin binds the installer, the kit and every check made here; nothing the
# account (or a process of it) changes afterwards reaches root, and the target installer is passed only options every kit knows.
PINNED_RUN = r"""set -eu
src=$1; size=$2; want=$3; shift 3
d=$(mktemp -d /var/tmp/frostline-update.XXXXXXXX)   # root 0700 in a sticky folder: no other account renames or enters it
trap 'rm -rf -- "$d"' EXIT
trap 'exit 1' HUP INT TERM
head -c "$size" < "$src" > "$d/kit"   # never more than was checked: a link to an endless file stops here too
got=$(sha256sum < "$d/kit" | cut -d' ' -f1)
if [ "$got" != "$want" ]; then echo "frostline update: the kit archive changed after it was checked; nothing was installed" >&2; exit 1; fi
if [ "$(od -An -tx1 -N4 -- "$d/kit" | tr -d '[:space:]')" = 28b52ffd ]; then
  command -v zstd >/dev/null || { echo "frostline update: this kit needs zstd. Run sudo apt-get install -y zstd, then retry." >&2; exit 2; }
  zstd -dcq -- "$d/kit" > "$d/kit.tar"; rm -f -- "$d/kit"
else mv -- "$d/kit" "$d/kit.tar"; fi
tar -xOf "$d/kit.tar" ./install/install.sh > "$d/install.sh"
rc=0; bash "$d/install.sh" --kit "$d/kit.tar" "$@" || rc=$?
exit "$rc"
"""


SELFTEST_FAILED = 4   # install.sh's exit code: the kit is in, its self-test failed, its last lines name the way back


def pinned_install_argv(archive: Path, size: int, sha256: str, *args: str) -> list[str]:
    """the root command that installs from root's copy of ARCHIVE (SIZE bytes with SHA256, both taken when it was checked)
    with ARGS: the copy's own install/install.sh runs with --kit set to that copy"""
    return ['sh', '-c', PINNED_RUN, 'frostline-update', str(archive), str(size), sha256, *args]


def _root(argv: list[str], interactive: bool, heard: list[str] | None = None) -> int:
    """the root command's exit code; its output goes to stderr. Off a terminal HEARD gets its lines too (installer_said reads them)"""
    command = [SUDO] + ([] if interactive else ['-n']) + argv
    stdin = None if interactive else subprocess.DEVNULL
    if heard is None or sys.stderr.isatty():
        return subprocess.run(command, stdout=sys.stderr, stderr=sys.stderr, stdin=stdin).returncode
    # The installer writes into a file in memory that this follows, never into a pipe of ours: it must end what it began when this command is
    # killed (a time limit, an agent that gives up). MEASURED 12-23: with a pipe it stopped at its next line, half-way through a switch.
    try:
        said = os.memfd_create('frostline-update')
    except OSError:   # vm.memfd_noexec=2 refuses one: a file without a name does the same
        said, name = tempfile.mkstemp()
        os.unlink(name)
    text, at = codecs.getincrementaldecoder('utf-8')('replace'), 0
    fcntl.fcntl(said, fcntl.F_SETFL, os.O_APPEND)
    try:
        p, ended, rest = subprocess.Popen(command, stdout=said, stderr=said, stdin=stdin), False, ''
        while not ended:
            with contextlib.suppress(subprocess.TimeoutExpired):
                p.wait(0.1)
            ended = p.returncode is not None   # read once more after its end
            while chunk := os.pread(said, 1 << 16, at):
                at += len(chunk)
                new = text.decode(chunk)
                *lines, rest = (rest + new).split('\n')
                heard.extend(line.rstrip() for line in lines)
                with contextlib.suppress(OSError):   # nobody reads us any more: the installer still runs to its end
                    print(new, end='', file=sys.stderr, flush=True)
        heard.extend([rest.rstrip()] if rest else [])
    finally:
        os.close(said)
    return p.returncode


def installer_said(heard: list[str]) -> tuple[str, str]:
    """(the last failed line, the last next step) an installer printed, so an agent's answer carries them, not `see above` ('' = none)"""
    bad = [line[4:] for line in heard if re.match(r'  [\u2717x] \S', line)]   # its own mark: a program's line is indented further, or not at all
    step = [line.split('Next:', 1)[1].strip() for line in heard if re.match(r'    Next: +\S', line)]
    return ' '.join(bad[-1].split()) if bad else '', step[-1] if step else ''


def doctor_said(home: Path) -> tuple[str, str]:
    """(the first failed check, its fix) from the active kit's doctor, for an agent whose installer spoke to the terminal alone ('' = none)"""
    found = _as_account(home, ['doctor', '--json'], interactive=False)
    bad = [c for c in found.get('checks') or [] if c.get('status') == 'fail']
    return (f"{bad[0].get('name')}: {bad[0].get('saw')}", str(bad[0].get('fix') or '')) if bad else ('', '')


def _as_account(home, args, interactive, capture=True):
    """a command of the active kit's CLI, run as this account through its own core (the installed front)"""
    argv = ['/usr/local/bin/frostline'] + list(args)
    env = dict(os.environ, FROSTLINE_OUTPUT='json')
    if capture:
        p = subprocess.run(argv, capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL)
        try:
            return json.loads(p.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return {'ok': False, 'rc': p.returncode, 'stderr': p.stderr[-400:]}
    return subprocess.run(argv, stdout=sys.stderr, stderr=sys.stderr, env=dict(os.environ, FROSTLINE_OUTPUT='human')).returncode


def _state_dir():
    return os.environ.get('FROSTLINE_STATE') or os.path.expanduser('~/.local/state/frostline')


STOP_BG_PY = r"""
import contextlib, fcntl, json, os, pwd, select, signal, stat, sys, time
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
    launches = []
    with contextlib.suppress(ProcessLookupError):
        signal.pidfd_send_signal(pfd, signal.SIGSTOP)   # a stopped job starts no further launch while they are listed
    try:
        launches = launches_of(pid, uid)
    finally:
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
    await_launches(launches)
    return pid


def await_launches(fds):
    # A launch outlives its job and goes on to bring a session up, which the take-down that follows misses while it is not
    # recorded yet: an install then left that session on bgcache for its 23 minutes (lab 7, 12-03). Each gets 20 seconds
    # to end by itself (a warm one is up in ten; a longer one is recorded by then). It is never signalled: a launch killed
    # between starting its supervisor and recording it leaves a session no `down` of the installer finds (lab 7).
    end = time.monotonic() + 20
    for fd in fds:
        poll = select.poll()
        poll.register(fd, select.POLLIN)
        poll.poll(max(0, int((end - time.monotonic()) * 1000)))
        os.close(fd)


def launches_of(job, uid):
    # The pidfds of the launches a cache job is running: its own children that run `--device bgcache ... up`.
    found = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            fd = os.pidfd_open(int(name))   # before the reads: the signal reaches the process they described, or none
        except OSError:
            continue
        try:
            with open("/proc/%s/stat" % name, "rb") as f:
                parent = int(f.read().rsplit(b")", 1)[1].split()[1])
            words = open("/proc/%s/cmdline" % name, "rb").read().split(b"\0")
            ours = parent == job and os.stat("/proc/%s" % name).st_uid == uid and b"bgcache" in words and b"up" in words
        except (OSError, ValueError, IndexError):
            ours = False
        if ours:
            found.append(fd)
        else:
            os.close(fd)
    return found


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
    return _as_account(home, ['_warm-wait', '--since', '%.0f' % since, '--timeout', os.environ.get('FROSTLINE_UPDATE_WARM_S', '900')],
                       interactive)


def previous_kit(home: str | Path) -> tuple[Path, bool]:
    """(prev, versioned): the kit to roll back to. Versioned (root ruling 9: PREFIX is a link into PREFIX-kits) it is
    PREFIX-kits/prev; an unversioned install keeps PREFIX.prev."""
    home = Path(home)
    if home.is_symlink():
        return Path(str(home) + '-kits') / 'prev', True
    return Path(str(home) + '.prev'), False


UNFINISHED = '.unfinished'   # install.sh CORE_HOLD_SH writes it into PREFIX-kits: {from, to, by: kit folders, runs: a folder in /run}


def unfinished_install(home: str | Path) -> dict[str, str] | None:
    """The install that was cut off here between the stop of the core and its end (a power cut, `kill -9`): {from, to, by}, `by` the kit
    whose installer it was. None when the last one came to its end, when one is at work, or when another kit is active than those two."""
    try:
        mark = json.loads((Path(str(home) + '-kits') / UNFINISHED).read_text())
        said = {k: str(mark[k]) for k in ('from', 'to', 'by', 'runs')}
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if os.path.isdir(said.pop('runs')) or os.path.basename(os.path.realpath(home)) not in (said['from'], said['to']):
        return None
    return said


def rollback_to(home: str | Path, prev: Path) -> tuple[Path, str]:
    """(the kit `--rollback` goes to, why it is another than PREFIX-kits/prev): after a cut the active and the previous kit alone do not say it"""
    cut, kits = unfinished_install(home), Path(str(home) + '-kits')
    if cut and cut['from'] != cut['to']:
        if cut['by'] == cut['from'] and (kits / cut['to']).is_dir():   # a rollback: MEASURED 12-23, the second one went the other way
            return kits / cut['to'], 'finished' if os.path.realpath(home) == str(kits / cut['to']) else ''
        if cut['by'] != cut['from'] and os.path.basename(os.path.realpath(home)) == cut['from']:
            return Path(os.path.realpath(home)), 'stays'   # MEASURED 12-23: it went to the kit before the active one, two back from the update
    return Path(os.path.realpath(prev)), ''


def killed_copies_go(folder: str = '/var/tmp') -> None:
    """The archive copies of this account's updates that were killed (about 0.3 GB each) go. One that runs holds its folder's lock; one
    from before that lock is told by its age."""
    import shutil
    for d in Path(folder).glob('frostline-update-????????'):
        with contextlib.suppress(OSError):
            fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                st = os.fstat(fd)
                if st.st_uid == os.geteuid() and time.time() - st.st_mtime > 3600:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    shutil.rmtree(d, ignore_errors=True)
            finally:
                os.close(fd)


def _account():
    """the account this update is for: the one that runs it (the installer is told it, so it never guesses from sudo)"""
    return subprocess.run(['id', '-un'], capture_output=True, text=True).stdout.strip()


def refuse_devices_up(home, interactive, again):
    """root 12-14: an update hands off to the TARGET kit's installer and a rollback lands on an older kit's: one with no devices-up
    guard, or one that reads only the caller's devices, replaced the kit under a parked device and left the core dead
    (dead-resources-pinned; MEASURED lab 9, 4.38.38). The ACTIVE kit's installer checks first, as root, for every account in the
    team registry (`--devices-check`: free standbys ended, exit 3 with the devices still up named); nothing is handed off otherwise."""
    inst = os.path.join(os.path.realpath(home), 'install/install.sh')
    command = [SUDO] + ([] if interactive else ['-n']) + ['bash', inst, '--devices-check', '--prefix', str(home), '--user', _account()]
    p = subprocess.run(command, capture_output=True, text=True, stdin=None if interactive else subprocess.DEVNULL)
    said = [line.strip() for line in (p.stderr or '').splitlines() if line.strip()]
    if p.returncode == 0:
        return
    if p.returncode == 2 and 'install.sh: unknown option --devices-check (see --help)' in said:
        # the active kit predates the guard (4.38.38 and older): only an updater newer than the active kit gets here (a canary or
        # pr_proof restore runs the candidate's updater over the last candidate's kit). Such a kit is updated the way it always
        # was: its free standbys ended, the caller's own devices refused by the installer it hands off to.
        print('frostline update: the active kit has no devices-up check (older than 4.38.39); its free standbys are ended instead',
              file=sys.stderr)
        stop_free_standbys()
        return
    if p.returncode == 3 and said:
        raise UpdateError(said[-1].replace('then this installer again (the core was not touched)',
                                           f'then {again} again (nothing was changed)'),
                          next=our_command('device', 'list'), hint='each account ends its own phones; then the same update again')
    why = said[-1] if said else f'exit {p.returncode}'
    raise UpdateError(f'the active kit could not check that every device is down, so nothing was changed ({why})')


def first_setup_again(home, interactive):
    """SEC-3084: the installer this update handed off to failed. --devices-check left the first setups it ended for that installer to
    start again, and an older one does not know them: the active kit's installer starts them (no answer changes this update's)."""
    _root(['bash', os.path.join(os.path.realpath(home), 'install/install.sh'), '--first-setup-again', '--prefix', str(home),
           '--user', _account()], interactive)


GET = 'install/get.sh'   # the install line's own script, the kit's copy: the release key and the sums are looked at there and nowhere else


# no command: an agent runs the `next` it is given
ASK_FIRST = 'ask the person whose machine this is; after their yes, give the same command with --yes'


def own_kit_needed(message: str) -> UpdateError:
    """a refusal whose way on is a kit that the person names"""
    return UpdateError(message, next=our_command('update', '--help'), hint='--from KIT.tar --sha256 HEX takes a kit that you downloaded or built')


@contextlib.contextmanager
def ended_like_ctrl_c() -> Generator[None, None, None]:
    """SIGTERM, as an agent's time limit sends it, and SIGHUP of a terminal that closes end this process by its `finally` lines too, not on
    the spot: what it downloads goes. A signal that whoever started it had set aside (nohup) stays so."""
    before = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGHUP)}
    for s, was in before.items():
        if was != signal.SIG_IGN:
            signal.signal(s, lambda got, _: sys.exit(128 + got))
    try:
        yield
    finally:
        for s, was in before.items():
            signal.signal(s, was)


def _get_sh(home: str | Path, option: str, env: dict[str, str]) -> list[str]:
    """what the kit's own get.sh answers to OPTION (--look, --fetch), word by word; what it says on the way goes to stderr as it comes"""
    script = Path(os.path.realpath(home), GET)
    if not script.is_file():
        raise own_kit_needed(f'this kit has no {GET}: name a kit with --from')
    # a process group of its own: get.sh and the curl under it end with this process, whatever ends it
    p = subprocess.Popen(['bash', str(script), option], stdout=subprocess.PIPE, text=True, stdin=subprocess.DEVNULL, env={**os.environ, **env},
                         process_group=0)
    try:
        answer = p.communicate()[0].strip()
    except BaseException:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(p.pid, signal.SIGTERM)
        p.wait()
        raise
    if p.returncode or not answer:
        why = answer.removeprefix('no ').removesuffix(': nothing was installed') or 'the newest release could not be fetched (see above)'
        raise own_kit_needed(f'{why}; nothing was changed')
    return answer.split(' ', 3)


def asked(what: str, whole: str, interactive: bool, yes: bool, short: str = '') -> None:
    """a person decides what changes the whole machine: at a terminal once, else with --yes"""
    if yes:
        print(f'frostline update: {short or what}', file=sys.stderr, flush=True)
        return
    if not (interactive and sys.stderr.isatty()):
        raise UpdateError(f'{what}. {whole} Nothing was changed: a person decides this', hint=ASK_FIRST)
    print(f'frostline update: {what}. {whole}\n  Go ahead? [y/N] ', end='', file=sys.stderr, flush=True)
    if sys.stdin.readline().strip().lower() not in ('y', 'yes'):
        raise UpdateError('nothing was changed', next=our_command('update'), hint='it asks again')


def newest_release(home: str | Path, interactive: bool, work: Path, yes: bool) -> tuple[Path, str] | None:
    """`frostline update` alone: the newest release's kit, checked by get.sh, in WORK, and its sha256; None when this box has that version.
    A kit that is no release (a contributor's) and one newer than the newest release stay: the person has them on purpose. The kit is the whole
    machine's and many of our answers name this command as the next step, so a person decides it: at a terminal once, else with --yes."""
    have = (kit_release(home) or '').removeprefix('canon ')
    if not have:
        raise own_kit_needed(f'the active kit is not a release ({_kit_label(home)}), so it is not replaced unasked')
    folder = {'FROSTLINE_DIR': str(work)}   # never ~/frostline: the look would make it, and judge who can write there
    _, new, tag, size = _get_sh(home, '--look', folder)
    if new == have:
        return None
    if version_parts(new) < version_parts(have):
        raise UpdateError(f'the active kit ({have}) is newer than the newest release ({new}); nothing was changed',
                          next=our_command('update', '--list'), hint='the kits on this box')
    comes = f"{f'release {tag}' if tag != '-' else 'a release'}, kit {new} (this box has {have}{f', {int(size) / 1e6:.0f} MB to download' if int(size) else ''})"
    asked(f'there is {comes}', 'It changes the kit of the whole machine, for every account on it, and every device has to be down.', interactive, yes, comes)
    refuse_devices_up(home, interactive, 'frostline update')   # before the download, not after it
    pinned = {} if tag == '-' else {'FROSTLINE_VERSION': tag}   # the release that was looked at, when another one comes out meanwhile
    _, sha256, kit = _get_sh(home, '--fetch', folder | pinned)
    return Path(kit), sha256


def finish_install(a: argparse.Namespace, home: str | Path, prev: Path, interactive: bool, t0: float) -> dict[str, Any]:
    """`frostline update` on the newest release whose install was cut off or failed after the switch: "already on the newest release" was not the
    whole truth. The active kit's own installer goes on from its own folder, with no download. The same question as for a newer release."""
    frm = _kit_label(home)
    asked(f'the last install of {frm} did not finish', 'Finishing it stops Frostline for every account on this machine, and every device has to be down.',
          interactive, getattr(a, 'yes', False))
    refuse_devices_up(home, interactive, 'frostline update')
    kit, prev_before = os.path.realpath(home), _kit_label(prev) if (prev / 'stack/KIT-FILES.json').is_file() else None
    argv = ['bash', os.path.join(kit, 'install/install.sh'), '--yes', '--kit', kit, '--keep-prev', '--prefix', str(home), '--user', _account()]
    t1, heard = time.time(), []
    if rc := _root(argv + (['--no-prewarm'] if getattr(a, 'no_warm', False) else []), interactive, heard):
        raise installer_failed(home, prev, frm, prev_before, interactive, rc, heard)
    return {'ok': True, 'cmd': 'update', 'route': 'installed', 'from': frm, 'to': _kit_label(home), 'finished': True, 'install_s': round(time.time() - t1, 1),
            'warm_up': _warm_installed(home, t1, a, interactive), 'seconds': round(time.time() - t0, 1),
            'message': f'the last install of {frm} is finished now; the kit is the same', 'next': our_command('app', 'list'), 'hint': START}


def version_parts(version: str) -> list[int]:
    return [int(part) for part in version.split('.')]


def installed_update(a, home):
    t0 = time.time()
    interactive = sys.stdin.isatty()
    prev, versioned = previous_kit(home)
    if getattr(a, 'lab_validation', False) and (not a.rollback or a.list or not versioned):
        raise UpdateError('--lab-validation requires a versioned installed rollback')
    if a.list:
        return {'ok': True, 'cmd': 'list', 'route': 'installed', 'active': str(home), 'active_kit': _kit_label(home),
                'prev': str(prev) if prev.is_dir() else None, 'prev_kit': _kit_label(prev) if prev.is_dir() else None}
    if a.rollback and a.src is not None:
        raise UpdateError('--rollback and --from are mutually exclusive')
    prev, versioned = previous_kit(home)
    if a.rollback:
        if not (prev / 'stack/KIT-FILES.json').is_file():
            raise UpdateError('nothing to roll back to (%s is missing)' % prev)
        frm, to = _kit_label(home), _kit_label(prev)
        if not versioned:
            raise UpdateError('this install keeps its previous kit as %s.prev (an unversioned kit); install a kit once to move to versioned kits' % home)
        # REVIEW-1430 F4: the active kit's installer re-activates the previous kit's directory (no unpack): it flips PREFIX, prunes
        # what nothing uses and restarts the core. Running devices keep their kit.
        goes_to, why = rollback_to(home, prev)
        target, note = str(goes_to), None
        if why:
            note = (f'the last update broke off before it switched, so {frm} stays; frostline update --rollback once more goes to {to}' if why == 'stays'
                    else f'the last rollback broke off after it switched, so this one finished it; frostline update --rollback once more goes to {to}')
            to = _kit_label(target)
        argv = ['bash', os.path.join(os.path.realpath(home), 'install/install.sh'), '--yes', '--kit', target, '--keep-prev',
                '--prefix', str(home), '--user', _account()]
        if getattr(a, 'no_warm', False):
            argv.append('--no-prewarm')
        if getattr(a, 'lab_validation', False):
            argv.append('--lab-validation')
        refuse_devices_up(home, interactive, 'frostline update --rollback')
        heard: list[str] = []
        if rc := _root(argv, interactive, heard):
            if rc == SELFTEST_FAILED:   # the installer ran to its end: it named what failed and the next step
                why, named = installer_said(heard)
                raise UpdateError(f"the kit before is active again, but its self-test failed ({why or 'see above'})", said=True, **(way_on(named) or {'next': our_command('doctor')}))
            first_setup_again(home, interactive)
            if _kit_label(home) == to:
                # the mark of the cut is still there: the same command once more goes on with the setup of this kit (MEASURED 12-30, 24 s)
                if rollback_to(home, prev)[1] == 'finished':
                    raise UpdateError('the rollback kit is active, but setup did not finish (see above)', next=our_command('update', '--rollback'),
                                      hint='once more: it finishes this rollback and does not go back a further kit', ways=(our_command('doctor'),))
                raise UpdateError('the rollback kit is active, but setup did not finish (see above)', next=our_command('doctor'))
            raise UpdateError(f'rollback could not re-activate {target} (see installer output)')
        warm = _warm_installed(home, t0, a, interactive)
        return {'ok': True, 'cmd': 'rollback', 'route': 'installed', 'from': frm, 'to': to, 'kit_dir': target,
                'warm_up': warm, 'seconds': round(time.time() - t0, 1), 'prev_now': _kit_label(prev), 'note': note}
    if a.src is not None and not a.src:   # an empty variable in a script means a kit, never the newest release
        raise own_kit_needed('--from names no kit')
    if a.sha256 is not None and a.src is None:
        raise own_kit_needed('--sha256 is the sum of the kit that --from names')
    killed_copies_go()
    work = Path(tempfile.mkdtemp(prefix='frostline-update-', dir='/var/tmp'))   # 0700, this account's: root reads it through sudo
    held = os.open(work, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(held, fcntl.LOCK_SH)
        if a.src is not None:
            archive, archive_sha = fetch_tarball(a.src, a.sha256, work)
        else:
            with ended_like_ctrl_c():   # no longer than the download: an installer that runs is not cut off by it
                found = newest_release(home, interactive, work, getattr(a, 'yes', False))
            if not found and unfinished_install(home):
                return finish_install(a, home, prev, interactive, t0)
            if not found:
                return {'ok': True, 'cmd': 'update', 'route': 'installed', 'unchanged': True, 'newest': True, 'to': _kit_label(home),
                        'message': 'already on the newest release; nothing changed'}
            archive, archive_sha = found
        archive_size = archive.stat().st_size
        tar_path = unpack_zstd(archive, work)
        kf = validate_kit(tar_path)
        with tarfile.open(tar_path) as t:
            try:
                inst = t.extractfile('./install/install.sh').read()
            except (KeyError, AttributeError):
                raise UpdateError('the kit carries no install/install.sh')
        if not installer_supports_keep_prev(inst):
            raise UpdateError('%s is older than the alpha release and can\'t be an update target (its installer cannot keep '
                              'the active kit for --rollback); nothing was changed' % _tar_kit_label(kf), next=our_command('update', '--list'), hint=OLD_KIT_HINT)
        if tar_path != archive:   # root decompresses its own copy: this one was only read for the checks above
            tar_path.unlink()
        frm = _kit_label(home)
        same = bool(kf.get('content_sha256')) and kf.get('content_sha256') == _kit_sha(home)
        prev_before = _kit_label(prev) if (prev / 'stack/KIT-FILES.json').is_file() else None
        argv = pinned_install_argv(archive.resolve(), archive_size, archive_sha, '--yes', '--keep-prev', '--user', _account())
        if getattr(a, 'no_warm', False):
            # canon4.34: setup's prewarm (one Settings launch, once per kit (canon4.34 r8; was: when the core changed)) is kept by default on this route. It
            # seeds and saves LaunchServices' system store for the new kit: without it every launch that ends within ~20 s
            # re-seeds the store (MEASURED fresh VM, kit r4: Bluesky/NetNewsWire/CompatProbe/Mastodon 72-82 s each after an
            # update, lsd_system_store source=seed every time; the same apps 8.5-9 s on 4.33 with source=cache).
            argv.append('--no-prewarm')
        t1 = time.time()
        refuse_devices_up(home, interactive, 'frostline update')
        heard: list[str] = []
        rc = _root(argv, interactive, heard)
        if rc:
            raise installer_failed(home, prev, frm, prev_before, interactive, rc, heard)
        install_s = round(time.time() - t1, 1)
        warm = _warm_installed(home, t1, a, interactive)
        has_prev = (prev / 'stack/KIT-FILES.json').is_file()
        out = {'ok': True, 'cmd': 'update', 'route': 'installed', 'from': frm, 'to': _kit_label(home),
               'content_sha256': (kf.get('content_sha256') or '')[:12], 'install_s': install_s, 'warm_up': warm,
               'seconds': round(time.time() - t0, 1), 'rollback_to': _kit_label(prev) if has_prev else None,
               'next': our_command('app', 'list'), 'hint': START + ('; update --rollback goes back to the previous kit' if has_prev and not same else '')}
        if same:   # canon4.35 (DOGFOOD-4.34 row 14): the installer only re-checked the kit already active
            out.update(unchanged=True, message='already on this kit; nothing changed')
        return out
    finally:
        import shutil
        shutil.rmtree(work, ignore_errors=True)
        os.close(held)

def switched(home, prev, frm, prev_before):
    """another kit is active than before, or another is the previous one (which stays the same after an update from a clone's kit)"""
    return _kit_label(prev) != prev_before or bool(frm) and _kit_label(home) != frm


def installer_failed(home, prev: Path, frm: str | None, prev_before: str | None, interactive: bool, rc: int, heard: list[str]) -> UpdateError:
    """what an installer that ended with RC says to the person, and the next step"""
    if rc != SELFTEST_FAILED:   # one that ran to its end has started them itself, and its last line is the way back
        first_setup_again(home, interactive)
    message, step = installer_failed_message(home, prev, frm, prev_before), {'hint': 'the installer named it (see above)'}
    # nothing heard: the terminal got the installer's lines, an agent's answer gets the doctor's, and never the way back unasked
    why, named = installer_said(heard) if heard or rc != SELFTEST_FAILED else doctor_said(home)
    # an installer that ran to its end names the way back itself, or the room that is missing: a disk that is too full is no fault of the kit
    back = any(line.startswith('    Go back:') for line in heard)
    own = rc == SELFTEST_FAILED and not back and bool(named or not heard)
    ways: tuple[str, ...] = ()
    if back and named and 'no phone has started on it yet' in why:   # it may be the machine: first try again, then go back
        step, ways = way_on(named), (our_command('update', '--rollback'),)
    elif not own and switched(home, prev, frm, prev_before) and (prev / 'stack/tools/frostline_nsd.py').is_file():
        step = {'next': our_command('update', '--rollback')}   # the kit was switched: the way back, whatever the installer named
    elif named:
        step = way_on(named)
    return UpdateError(message.replace('(see above)', f"({why.rstrip('.')})", 1) if why else message, said=rc == SELFTEST_FAILED, ways=ways, **step)


def installer_failed_message(home, prev, frm, prev_before):
    """canon4.35 (DOGFOOD-4.34 row 15): name PREFIX.prev only when it exists and holds the kit we came from."""
    msg = 'the kit installer failed (see above)'
    now_prev = _kit_label(prev) if (Path(prev) / 'stack/KIT-FILES.json').is_file() else None
    if now_prev and switched(home, prev, frm, prev_before):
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
    ap = argparse.ArgumentParser(prog='frostline update', description='Move to the newest release, or to a kit you name, and roll back.')
    ap.add_argument('--from', dest='src', help='a kit you name instead of the newest release: a path or an https URL')
    ap.add_argument('--sha256', help='the tarball sha256 (REQUIRED for a URL; checks a path too when given)')
    ap.add_argument('--yes', action='store_true', help='move to the newest release without the question (needed off a terminal; a person decides this)')
    if include_lab_validation:
        ap.add_argument('--lab-validation', action='store_true', help=argparse.SUPPRESS)
    ap.add_argument('--rollback', action='store_true', help='move back to the previous kit')
    ap.add_argument('--list', action='store_true', help='the kits on this box and which is active')
    ap.add_argument('--no-derive', action='store_true', help='switch without re-deriving (for a byte-identical kit)')
    ap.add_argument('--force-derive', action='store_true', help='re-derive even if the recipe did not change')
    ap.add_argument('--xctest-platform', help='with --derive: Xcode 26.6 iPhoneSimulator.platform/Developer copy')
    ap.add_argument('--warm', action='store_true', help='wait for the background warm-up after the switch')
    ap.add_argument('--no-warm', action='store_true', help='installed box: skip setup\'s prewarm launch after the switch. The first start of an app then builds the view and, when the new kit needs it, reads all of iOS once, about 30 s, and again at each start until an app without saved data was started')
    ap.add_argument('--no-gc', action='store_true', help='keep every cached resource view')
    ap.add_argument('--only-tarball', action='store_true', help=argparse.SUPPRESS)
    ap.add_argument('-v', '--verbose', action='store_true', help='show the tarball sha256')
    ap.add_argument('--json', action='store_true', help='one JSON object on stdout (the default when stdout is not a terminal)')
    ap.add_argument('-q', '--quiet', action='store_true')
    a = ap.parse_args(argv)
    try:
        home = installed_home()
        if home is not None and os.geteuid() == 0:
            # lab 4 t86: `sudo frostline update` used to fall through to the lab-tree path and say "no Frostline kit here"
            admin = os.environ.get('SUDO_USER') or 'your admin account'
            public_args = [] if a.lab_validation else argv
            raise UpdateError('run `frostline update` as %s, without sudo: it asks for sudo itself for the steps that need '
                              'root, and runs the rest as you' % admin,
                              next=our_command('update', *public_args))
        if home is not None and os.geteuid() != 0:
            res = installed_update(a, home)
            emit(res, a.json)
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
                       next=our_command('update', '--help'), hint='--from takes the tarball of a kit; --rollback goes back to the kit before')
        emit(res, a.json)
        return 0 if res.get('ok', True) else 1
    except UpdateError as e:
        if not (e.said and for_a_person(a.json)):
            emit({'ok': False, 'cmd': 'update', 'error': 'update-refused', 'message': str(e), **e.step()}, a.json)
        return 1
    except KeyboardInterrupt:   # at the question or in the download, whose files are gone by now; an installer says itself how far it came
        print('\nfrostline update: stopped', file=sys.stderr)
        return 130


def for_a_person(json_asked: bool) -> bool:
    """frostline_ui's rule (this file is installed alone, so it cannot ask it): words on a terminal, JSON off one or with --json"""
    mode = os.environ.get('FROSTLINE_OUTPUT', '')
    return not json_asked and mode != 'json' and (mode in ('human', 'plain') or sys.stdout.isatty())


def words(out: dict[str, Any]) -> list[str]:
    """an answer of this command as a person reads it; [] for one that only a script asks for"""
    cmd, took = out.get('cmd'), f" in {out['seconds']:.0f} s" if out.get('seconds') else ''
    after = [f'  {word:5} {text}' for word, text in (('Next:', out.get('next')), *(('Or:', way) for way in out.get('or') or ()), ('Hint:', out.get('hint'))) if text]
    if not out.get('ok', True):
        return ['frostline update: ' + str(out.get('message') or out.get('error') or 'it failed')] + after
    if out.get('unchanged'):
        return [f"Already on {out.get('to') or 'this kit'}{', the newest release' if out.get('newest') else ''}; nothing changed."]
    if cmd == 'rollback':
        lines = [f"Went back to {out.get('to') or out.get('rolled_back_to') or 'the previous kit'}{took}."]
        if note := out.get('note'):
            lines = [f'{note[0].upper()}{note[1:]}.']
    elif out.get('finished'):
        lines = [f"Finished the last install of {out['to']}{took}; the kit is the same.", *after]
    elif cmd == 'update' and out.get('to'):
        lines = [f"Updated from {out.get('from') or 'the previous kit'} to {out['to']}{took}.", *after]
    elif cmd == 'list' and 'active_kit' in out:
        lines = [f"Active kit:   {out['active_kit'] or out.get('active')}"]
        if out.get('prev_kit'):
            lines.append(f"Previous kit: {out['prev_kit']}   (frostline update --rollback goes back to it)")
    elif 'kits' in out:
        lines = [f"Active kit:   {out.get('current_release') or out.get('current_version')}   ({out.get('current_home')})"]
        lines += [f"Also here:    {kit['name']}" for kit in out['kits'] if kit['name'] != out.get('active')] + after
    else:
        return []
    warm = out.get('warm_up') or {}
    if warm.get('ok') is False:
        lines.append(f"The shared cache is not ready: {warm.get('message') or warm.get('state') or 'no answer'}   (frostline doctor says more)")
    return lines


def emit(obj: dict[str, Any], json_asked: bool = False) -> None:
    out = {k: v for k, v in obj.items() if v is not None}
    lines = words(out) if for_a_person(json_asked) else []
    if lines:
        print('\n'.join(lines), file=sys.stdout if out.get('ok', True) else sys.stderr)
    else:
        print(json.dumps(out, sort_keys=True))


if __name__ == '__main__':
    sys.exit(main())
