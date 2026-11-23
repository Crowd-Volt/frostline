"""lab 4 L4-0066: a locally generated iOS simulator shared cache (dyld_sim_shared_cache_arm64) as derived state.

The cache is built on this machine by the runtime's own builder (update_dyld_sim_shared_cache, verified against
the pinned runtime manifest by setup and retargeted to the simulator platform there), from exactly the image files
a launch's resource view resolves to plus this core's three host-support libraries. It is never shipped.

dyld_sim uses a locally built cache image only where the file it would otherwise load has the device, inode and
mtime the builder recorded (dyld-1378 Loader.cpp, rdar://76406035); any other image is loaded from disk while the
cached images keep their own pre-bound copies of it. That mix is what made earlier cache trials fault (two
libsystem_platform/malloc copies, one never initialized). So a cache is admitted for a launch only when EVERY image
it holds either matches its file exactly or has no file to load, and the prefix's host-support libraries are links
to the cache's own protected copies (a fresh tmpfs prefix can never match a recorded identity).

The generation is keyed by the verified runtime manifest, sealed base layer, resource-view key, and the
digests of the host-support libraries, loaders and builder tools. Outputs live in a
protected directory under the state root, are owner-read-only, and are hashed through the ordinary content
verifier (identity verdicts after the first full hash). A failure at any step leaves the launch on the
cache-free path with the reason recorded.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import time

VERSION = 4
# what a generation's bytes depend on in this module (input tree, identity rebinding, alias trie): change it whenever
# generation output semantics change. Admission and prefix-link changes do not invalidate published generations.
GENERATOR = 'lab4-s10-input-copies+identity-rebind+alias-trie+full-identities-v4-simulator-trie-extent'
KEEP_GENERATIONS = 3
BASE = 'dyld_sim_shared_cache_arm64'
HOST = ('libsystem_kernel.dylib', 'libsystem_platform.dylib', 'libsystem_pthread.dylib')
HOST_REL = tuple('usr/lib/system/' + n for n in HOST)
SYSTEM_ROOT = '/Volumes/SystemRoot'
TOOLS = ('update_dyld_sim_shared_cache.sim', 'dylib-order.txt', 'dirty-data-segments-order.txt')
NAME = re.compile(re.escape(BASE) + r'(?:\.[0-9]{2})?')
MACHO = (b'\xcf\xfa\xed\xfe', b'\xca\xfe\xba\xbe')
BUILD_SECONDS = 900
LOG_CAP = 16 << 20


def generation(runtime_manifest, base_receipt, view_key, host_digests, tool_digests, mldr_digest, dyld_digest):
    """Build the cache identity from authenticated runtime and builder inputs."""
    return {'version': VERSION, 'runtime_manifest': runtime_manifest, 'base_receipt': base_receipt, 'view': view_key,
            'host': {n: host_digests[n] for n in HOST}, 'tools': tool_digests,
            'mldr': mldr_digest, 'dyld': dyld_digest, 'generator': GENERATOR}


KITS_FILE = 'kit-generations.json'   # canon 4.37.1 (lab 3 v122): {kit id: {"key", "at"}} written at admission
ROLLBACK_ENV = 'FROSTLINE_ROLLBACK_KIT_PATHS'   # ':'-separated kit homes to protect (tests); default: rollback_kit_paths()


def kit_id(home):
    """A kit's identity across renames (/opt/frostline -> /opt/frostline.prev): the sha256 of its KIT-MANIFEST.sha256,
    else its resolved path. None when home is not a kit."""
    home = Path(home)
    try:
        return 'manifest:' + hashlib.sha256((home / 'KIT-MANIFEST.sha256').read_bytes()).hexdigest()
    except OSError:
        return ('path:' + str(home.resolve())) if home.is_dir() else None


def _this_kit():
    for parent in Path(__file__).resolve().parents:
        if (parent / 'KIT-MANIFEST.sha256').is_file():
            return parent
    return Path(os.environ['FROSTLINE_HOME']) if os.environ.get('FROSTLINE_HOME') else None


def rollback_kit_paths(root):
    """The kits a rollback goes back to: the installer's /opt/frostline.prev and `frostline update`'s <state>/kits/prev
    (root is <state>/protected/dyld/... on an installed box, so the state is found above it; FROSTLINE_STATE wins)."""
    if os.environ.get(ROLLBACK_ENV) is not None:
        return [Path(p) for p in os.environ[ROLLBACK_ENV].split(':') if p]
    paths = [Path('/opt/frostline.prev')]
    states = [Path(os.environ['FROSTLINE_STATE'])] if os.environ.get('FROSTLINE_STATE') else []
    states += [p.parent for p in Path(root).resolve().parents if p.name == 'protected']
    for st in states:
        paths.append(st / 'kits' / 'prev')
    return paths


def note_kit(root, gen_key, home=None):
    """Record which generation this kit admitted, so prune() keeps it while the kit is the rollback target. Never fails a
    launch: returns the kit id written, or None."""
    try:
        home = home or _this_kit()
        kid = kit_id(home) if home else None
        if not kid:
            return None
        path = Path(root) / KITS_FILE
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            data = {}
        if (data.get(kid) or {}).get('key') == gen_key:
            return kid
        data[kid] = {'key': gen_key, 'at': time.time(), 'home': str(home)}
        tmp = path.with_name(path.name + '.%d.tmp' % os.getpid())
        tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
        os.replace(tmp, path)
        return kid
    except Exception:
        return None


def protected_keys(root):
    """Generation keys of the rollback kits that exist now (see rollback_kit_paths), from KITS_FILE."""
    try:
        data = json.loads((Path(root) / KITS_FILE).read_text())
    except (OSError, ValueError):
        return set()
    keys = set()
    for home in rollback_kit_paths(root):
        kid = kit_id(home) if home.is_dir() else None
        if kid and (data.get(kid) or {}).get('key'):
            keys.add(data[kid]['key'])
    return keys


def prune(root, keep_key):
    """Derived state: keep this launch's generation (keep_key) and the generation of the kit a rollback goes back to
    (canon 4.37.1, lab 3 v122: a box that installed more than KEEP_GENERATIONS differently-keyed kits lost the previous
    release's cache, so a rollback rebuilt it: 217 s on the main lab), then the newest by directory time up to
    KEEP_GENERATIONS in all; remove the rest. FROSTLINE_DYLD_PRUNE_KEEP_ROLLBACK=0 = newest only (as before)."""
    root = Path(root)
    gens = sorted((p for p in root.iterdir() if re.fullmatch(r'[0-9a-f]{64}', p.name) and p.is_dir()),
                  key=lambda p: p.stat().st_mtime, reverse=True)
    pinned = {keep_key}
    if os.environ.get('FROSTLINE_DYLD_PRUNE_KEEP_ROLLBACK', '1') != '0':
        pinned |= protected_keys(root)
    keep = [p.name for p in gens if p.name in pinned]
    for p in gens:
        if len(keep) >= KEEP_GENERATIONS:
            break
        if p.name not in keep:
            keep.append(p.name)
    removed = []
    for p in gens:
        if p.name not in keep:
            # lab 3 v72 (L3-0376) / v75 (L3-0385): no file is chmod-ed. A carried generation hard-links its cache files and
            # host copies, and the mode lives on the inode: a chmod here made the other generation's copy writable, so it was
            # refused at admission (MEASURED lab 3 v74: canon 4.33's prune chmod-ed 0600 every file it removed). Unlinking
            # needs write permission on the (0700) directories only.
            shutil.rmtree(p)
            removed.append(p.name)
    return removed


def remove_dead_partials(root):
    """lab 3 v82 (L3-0405): an interrupted build leaves its working directory. `frostline down` (or a timeout) kills the
    builder's process group, and the `except` in generate() never runs: each <key>.staging-<pid> kept the 3-6 GB copy of its
    inputs and output (MEASURED lab 3: 5 of them, 26.5 GB, after five launches on new kits; 37 GB on lab 3 earlier). On
    start, every <64 hex>.staging-<pid> and .carry-<pid> whose process is gone is removed; a live pid (a build running in
    another launch, or a reused pid) is left alone. Nothing is chmod-ed: unlinking needs only the 0700 directories.
    Returns [(name, bytes)] of what was removed."""
    removed = []
    root = Path(root)
    try:
        entries = list(root.iterdir())
    except OSError:
        return removed
    for p in entries:
        m = re.fullmatch(r'[0-9a-f]{64}\.(?:staging|carry)-(\d+)', p.name)
        if not m or os.path.exists('/proc/%s' % m.group(1)) or p.is_symlink() or not p.is_dir():
            continue
        size = 0
        for dirpath, _, names in os.walk(p):
            for n in names:
                try:
                    size += os.lstat(os.path.join(dirpath, n)).st_size
                except OSError:
                    pass
        shutil.rmtree(p, ignore_errors=True)
        if not p.exists():
            removed.append((p.name, size))
    return removed


def key(gen):
    return hashlib.sha256(json.dumps(gen, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def tools(directory, sha, runtime_receipt):
    """The setup-verified builder and order files (frostline setup --runtime-tools): their receipt binds them to
    the sealed base layer's receipt and the pinned manifest digests. Returns the verified tool digests."""
    d = Path(directory).resolve(strict=True)
    s = d.lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o022:
        raise ValueError('runtime tools directory is not protected')
    receipt = json.loads((d / 'receipt.json').read_text())
    if receipt.get('kind') != 'frostline-runtime-tools' or receipt.get('runtime_receipt_sha256') != runtime_receipt:
        raise ValueError('runtime tools belong to another runtime')
    for name in TOOLS:
        row = receipt['files'][name]
        p = d / name
        st = p.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o222 or st.st_size != row['bytes']:
            raise ValueError('runtime tool is not an owned read-only file: ' + name)
        if sha(p) != row['sha256']:
            raise ValueError('runtime tool digest differs: ' + name)
    return {name: receipt['files'][name]['sha256'] for name in TOOLS}


def image_table(path):
    """[(install path, mtime, inode)] from the cache's image table, and the header fields admission checks."""
    with open(path, 'rb') as f:
        header = f.read(0x400)
        if len(header) < 0x1c8 or header[:16] != b'dyld_v1   arm64\x00':
            raise ValueError('not an arm64 dyld cache')
        platform, flags = struct.unpack_from('<II', header, 0xd8)
        if platform != 7 or not flags & 0x200 or not flags & 0x100:
            raise ValueError('not a locally built iOS simulator cache (platform %d flags 0x%x)' % (platform, flags))
        offset, count = struct.unpack_from('<II', header, 0x1c0)
        if not 0 < count < 100000:
            raise ValueError('invalid image count')
        f.seek(offset)
        table = f.read(32 * count)
        rows = []
        for i in range(count):
            _, mtime, inode, path_offset, _ = struct.unpack_from('<QQQII', table, 32 * i)
            f.seek(path_offset)
            name = f.read(1024).split(b'\0', 1)[0].decode()
            rows.append((name, mtime, inode))
    return rows


def identity_problems(rows, view_root, host_dir, limit=8):
    """Images whose file a launch would load instead of the cached copy (dyld_sim's device/inode/mtime test)."""
    view_root, host_dir = Path(view_root), Path(host_dir)
    dev = os.stat(view_root / 'usr/lib/dyld_sim').st_dev
    problems, matched, absent = [], 0, 0
    for name, mtime, inode in rows:
        rel = name.lstrip('/')
        p = host_dir / Path(rel).name if rel in HOST_REL else view_root / rel
        try:
            s = os.stat(p)
        except FileNotFoundError:
            if rel in HOST_REL:
                problems.append((name, 'host copy missing'))
            absent += 1   # dyld_sim finds no file to load at this path
            continue
        if (s.st_dev, s.st_ino, int(s.st_mtime)) == (dev, inode, mtime):
            matched += 1
        else:
            problems.append((name, 'identity (%d,%d,%d) != recorded (%d,%d,%d)' % (s.st_dev, s.st_ino, int(s.st_mtime), dev, inode, mtime)))
        if len(problems) >= limit:
            break
    return problems, matched, absent


def _identity(p):
    s = os.stat(p)
    return (s.st_dev, s.st_ino, int(s.st_mtime))


def _owned_read_only(p):
    s = p.lstat()
    return stat.S_ISREG(s.st_mode) and s.st_uid == os.getuid() and not s.st_mode & 0o222


HEAL_ENV = 'FROSTLINE_DYLD_HEAL'   # lab 3 v75 (L3-0385): '0' = refuse a cache file whose mode alone changed (as before)
CTIME_STRICT_ENV = 'FROSTLINE_DYLD_CTIME_STRICT'   # lab 3 v75 (L3-0386): '1' = an image's ctime must match too (as before)
WITHDRAW_ENV = 'FROSTLINE_DYLD_WITHDRAW'   # lab 3 v75 (L3-0385): '0' = keep a refused generation in place (as before)


def _read_only_or_healed(p, healed, *, read_only=False):
    """lab 3 v75 (L3-0385): _owned_read_only, except that a regular file of this user whose only problem is a write bit is
    made read-only again (and named in healed). Generations share cache files and host copies by hard link (carry, L3-0376),
    and a mode is the inode's: a kit whose prune() chmod-ed every file of a generation it removed (canon <= 4.33) made the
    surviving generation's copy 0600 with its bytes intact (MEASURED lab 3 v74/v75: d1a1523f's .01 and host copies, ctime =
    476ce765's publication, digests equal to the receipt), and admission refused it as 'cache output differs' for good. The
    caller's digest check follows, after the mode is restored, so a changed content is still refused.

    lab 3 v81 (review 4.35 F5): the heal re-materializes the file instead of chmod-ing it. A chmod keeps the inode, and a
    write descriptor opened while the file was writable stays valid: its holder could rewrite the bytes after the digest
    check, and dyld would map them. The bytes are copied (a reflink where the file system has one) into a new 0444 file in the
    same directory, fsync-ed, and renamed over the name, so the caller's digest check reads an inode no earlier descriptor can
    write. The old inode is left to its other hard links (another generation heals its own copy when it is admitted)."""
    s = p.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid():
        return False
    if not s.st_mode & 0o222:
        return True
    if read_only or os.environ.get(HEAL_ENV, '1') == '0':
        return False
    src = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    tmp = p.parent / ('.%s.heal-%d' % (p.name, os.getpid()))
    dst = -1
    try:
        if os.fstat(src).st_ino != s.st_ino:
            return False
        dst = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            import fcntl
            fcntl.ioctl(dst, 0x40049409, src)   # FICLONE: a reflink shares no writable state with the old inode
        except OSError:
            os.lseek(src, 0, os.SEEK_SET)
            while True:
                chunk = os.read(src, 1 << 20)
                if not chunk:
                    break
                view = memoryview(chunk)
                while view:
                    view = view[os.write(dst, view):]
        os.fsync(dst)
        os.fchmod(dst, 0o444)
        os.close(dst)
        dst = -1
        os.rename(tmp, p)
    except OSError:
        if dst >= 0:
            os.close(dst)
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return False
    finally:
        os.close(src)
    healed.append(str(p.name if p.parent.name != 'host' else 'host/' + p.name))
    return True


# refusals that mean the generation's own files or recorded identities no longer hold: a launch withdraws such a generation
# (L3-0385) so carry-forward or the background build can publish a good one under the same key. Protection problems (a
# directory a guest could write) and a receipt changing during admission (a concurrent writer) are not acted on.
WITHDRAW_REASONS = ('cache output differs', 'host-support copy differs', 'image count differs', 'image identity differs',
                    'image file changed since generation', 'alias identity differs', 'invalid cache file list',
                    'cache directory holds other cache files')


def withdraw(root, gen_key, reason):
    """lab 3 v75 (L3-0385): move a refused generation out of its key (renamed, then removed) so the key can be published
    again. Before, a generation refused once stayed under its key: carry and the background build both skip an existing key,
    so every later launch of that kit ran uncached (MEASURED lab 3 v74: 'cache output differs' on every setup and up).
    Returns the record, or None when the reason is not one of WITHDRAW_REASONS or the switch is off."""
    if os.environ.get(WITHDRAW_ENV, '1') == '0' or not any(str(reason).startswith(r) for r in WITHDRAW_REASONS):
        return None
    root = Path(root)
    d = root / gen_key
    if not re.fullmatch(r'[0-9a-f]{64}', gen_key) or d.is_symlink() or not d.is_dir():
        return None
    aside = root / ('%s.refused-%d' % (gen_key, os.getpid()))
    os.rename(d, aside)
    shutil.rmtree(aside, ignore_errors=True)
    return {'withdrawn': gen_key, 'reason': str(reason)[:200]}


ADMISSION_VERDICT_VERSION = 1


def _receipt_identity(p):
    s = os.lstat(p)
    return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]


def _verdict_path(verdict_dir, gen_key):
    return Path(verdict_dir) / ('dyld-admission-%s.json' % gen_key)


def admit(root, gen, sha, protection, writable_roots, view_root, view_binding=None, verdict_dir=None, *, read_only=False):
    """Admit a generation and record the kit association when writes are allowed."""
    out = _admit(root, gen, sha, protection, writable_roots, view_root, view_binding=view_binding, verdict_dir=verdict_dir,
                 read_only=read_only)
    if not read_only:
        out['kit'] = note_kit(root, out['key'])
    return out


def _admit(root, gen, sha, protection, writable_roots, view_root, view_binding=None, verdict_dir=None, *, read_only=False):
    """The admitted generation for this launch, or ValueError with the reason. view_root is the Linux path of the
    DYLD_ROOT_PATH this launch gives the app (its resource view).

    lab 4 L4-0090 (opt-in, run.py --dyld-admission-verdict): view_binding = the resource view generation this launch mounted
    read-only ({'key', 'identity'}: its view-cache key and the full lstat tree identity recorded when it was built, which the
    view cache re-checks in the background and revokes the launch on any difference) and verdict_dir = the protected verdict
    store. After a full admission against that view, the result is recorded (owner-only, outside every guest root) with the
    receipt's identity and the identities of the cache files and host copies. A later admission of the same generation against
    the same view generation takes the image table, image identities and aliases from that record instead of reading the cache
    and stat-ing every image of the view (MEASURED after a cache drop: 1,664 image stats of inode tables and directories, the
    largest part of the admission stage). Everything else is checked as before: protection of every directory, the receipt (its
    identity must equal the recorded one), the cache file list and digests, the host-support copies. What the record trusts is
    exactly what the view's own reuse already trusts: the stored view is unchanged until its background tree check. Without a
    binding (the default, and every direct caller) the full checks run unchanged."""
    timing = {}
    t_start = time.monotonic()
    root = Path(root).resolve(strict=True)
    t_prot = time.monotonic()   # lab 4 L4-0093: the protection checks are timed (MEASURED 0.17 s against 2,027 roots)
    for d in (root, root / key(gen)):
        problem = protection(d, writable_roots)
        if problem:
            raise ValueError(problem)
    timing['protection_s'] = round(time.monotonic() - t_prot, 4)
    directory = root / key(gen)
    receipt_path = directory / 'receipt.json'
    if receipt_path.is_symlink() or not _owned_read_only(receipt_path) or receipt_path.stat().st_size > 1 << 20:
        raise ValueError('unprotected cache receipt')
    before = receipt_path.stat()
    receipt = json.loads(receipt_path.read_text())
    if receipt.get('kind') != 'frostline-derived-dyld-cache' or receipt.get('generation') != gen:
        raise ValueError('cache generation differs')
    names = [r['name'] for r in receipt['files']]
    if BASE not in names or len(set(names)) != len(names) or not all(NAME.fullmatch(n) for n in names):
        raise ValueError('invalid cache file list')
    present = sorted(p.name for p in directory.iterdir() if NAME.fullmatch(p.name))
    if present != sorted(names):
        raise ValueError('cache directory holds other cache files')
    healed = []
    for row in receipt['files']:
        p = directory / row['name']
        if not _read_only_or_healed(p, healed, read_only=read_only) or p.stat().st_size != row['bytes'] or sha(p) != row['sha256']:
            raise ValueError('cache output differs: ' + row['name'])
    if healed:
        timing['healed'] = healed
    host = directory / 'host'
    t_prot = time.monotonic()
    problem = protection(host, writable_roots)
    timing['protection_s'] = round(timing['protection_s'] + time.monotonic() - t_prot, 4)
    if problem:
        raise ValueError(problem)
    for n in HOST:
        p = host / n
        if not _read_only_or_healed(p, healed, read_only=read_only) or sha(p) != gen['host'][n]:
            raise ValueError('host-support copy differs: ' + n)
    if healed:
        timing['healed'] = healed
    timing['receipt_files_s'] = round(time.monotonic() - t_start, 4)
    bound = None
    if view_binding is not None and verdict_dir is not None and view_binding.get('key') and view_binding.get('identity'):
        bound = {'version': ADMISSION_VERDICT_VERSION, 'key': key(gen), 'receipt': _receipt_identity(receipt_path),
                 'files': {r['name']: _receipt_identity(directory / r['name']) for r in receipt['files']},
                 'host': {n: _receipt_identity(host / n) for n in HOST}, 'view_key': view_binding['key'],
                 'view_identity': view_binding['identity'], 'view_root_dev': os.stat(Path(view_root) / 'usr/lib/dyld_sim').st_dev}
        vp = _verdict_path(verdict_dir, bound['key'])
        try:
            vs = vp.lstat()
            recorded = json.loads(vp.read_text()) if stat.S_ISREG(vs.st_mode) and vs.st_uid == os.getuid() and not vs.st_mode & 0o077 else None
        except (OSError, ValueError):
            recorded = None
        if recorded and {k: recorded.get(k) for k in bound} == bound:
            after = receipt_path.stat()
            if (before.st_ino, before.st_mtime_ns, before.st_ctime_ns) != (after.st_ino, after.st_mtime_ns, after.st_ctime_ns):
                raise ValueError('cache receipt changed during admission')
            timing['total_s'] = round(time.monotonic() - t_start, 4)
            return {'key': key(gen), 'directory': str(directory), 'images': recorded['images'], 'matched': recorded['matched'],
                    'absent': recorded['absent'], 'receipt_sha256': sha(receipt_path), 'files': receipt['files'], 'generation': gen,
                    'verdict': 'recorded admission of this view generation', 'timing': timing}
    rows = image_table(directory / BASE)
    timing['image_table_s'] = round(time.monotonic() - t_start, 4)
    if len(rows) != receipt['images']:
        raise ValueError('image count differs from the receipt')
    problems, matched, absent = identity_problems(rows, view_root, host)
    timing['image_identities_s'] = round(time.monotonic() - t_start, 4)
    if problems:
        raise ValueError('image identity differs: %s: %s' % problems[0])
    # lab 3 v75 (L3-0386): a difference in ctime alone is accepted (the carry's rule, _carry_check): another kit's view build
    # hard-links the same runtime inodes, which bumps their ctime only, and the kit rolled back to was refused for good
    # (MEASURED lab 3 v75 R2 step 3: 'image file changed since generation: .../RawCamera' after kit B's view build). Device,
    # inode, size and mtime_ns must still match, and dyld_sim's own identity test above still runs. Kill switch
    # FROSTLINE_DYLD_CTIME_STRICT=1.
    strict = os.environ.get(CTIME_STRICT_ENV, '0') == '1'
    ctime_only = 0
    for name, ident in receipt.get('identities', {}).items():
        try:
            s = os.stat(Path(view_root) / name.lstrip('/'))
        except FileNotFoundError:
            continue
        if [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns] != ident:
            if strict or [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns] != list(ident[:4]):
                raise ValueError('image file changed since generation: ' + name)
            ctime_only += 1
    if ctime_only:
        timing['ctime_only'] = ctime_only
    if 'identities' not in receipt:
        raise ValueError('generation has no full image identities')
    recorded = {name: (mtime, inode) for name, mtime, inode in rows}
    dev = os.stat(Path(view_root) / 'usr/lib/dyld_sim').st_dev
    for alias, name in receipt.get('aliases', []):   # an alias that no longer resolves to its image's file would split it
        try:
            s = os.stat(Path(view_root) / alias.lstrip('/'))
        except FileNotFoundError:
            continue
        if name not in recorded or (s.st_dev, s.st_ino, int(s.st_mtime)) != (dev, recorded[name][1], recorded[name][0]):
            raise ValueError('alias identity differs: ' + alias)
    after = receipt_path.stat()
    if (before.st_ino, before.st_mtime_ns, before.st_ctime_ns) != (after.st_ino, after.st_mtime_ns, after.st_ctime_ns):
        raise ValueError('cache receipt changed during admission')
    timing['total_s'] = round(time.monotonic() - t_start, 4)
    if bound is not None and not read_only:   # L4-0090: record this full admission for the same view generation
        try:
            vp = _verdict_path(verdict_dir, bound['key'])
            tmp = vp.with_name(vp.name + '.%d.tmp' % os.getpid())
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w') as f:
                json.dump(dict(bound, images=len(rows), matched=matched, absent=absent, recorded=time.time()), f)
            os.replace(tmp, vp)
            timing['verdict'] = 'recorded'
        except OSError as error:
            timing['verdict'] = 'not recorded: %r' % (error,)
    return {'key': key(gen), 'directory': str(directory), 'images': len(rows), 'matched': matched, 'absent': absent,
            'receipt_sha256': sha(receipt_path), 'files': receipt['files'], 'generation': gen, 'timing': timing}


ROOT_LINKS = ('System', 'Developer')


def link_roots(prefix, view_root):
    """Images served from the cache report their install name (/System/Library/...) as their path (dyld PrebuiltLoader
    path()), where images loaded from disk report a rooted or real path. NSBundle bundleForClass:, CFBundle and dladdr
    users then open /System/... in the prefix, which has no such directory: SwiftUI's systemAssetManager force-unwrap
    trapped (MEASURED Ice Cubes). As a simulator on a Mac sees those paths, the prefix's missing top-level System and
    Developer become links to the launch's runtime view, written as Darling host paths (/Volumes/SystemRoot/<view>):
    the view's own escaping relative links (the CoreGlyphs bundle) then resolve exactly as they do for an image loaded
    from the view; through a prefix-relative link Darling clamps them at the prefix root and SFSCoreGlyphsBundle +public
    returned nil (MEASURED). Names the prefix has are never replaced."""
    out = []
    prefix, view_root = Path(prefix), Path(view_root)
    for name in ROOT_LINKS:
        p = prefix / name
        if os.path.lexists(p) or not (view_root / name).is_dir():
            continue
        target = SYSTEM_ROOT + str(view_root / name)
        os.symlink(target, p)
        out.append({'path': str(p), 'target': target})
    return out


def link_host(prefix, directory):
    """Point the prefix's host-support libraries at the generation's protected copies, written as Darling resolves
    an absolute link (/Volumes/SystemRoot/<host path>). Returns the replaced paths."""
    out = []
    for rel in HOST_REL:
        p = Path(prefix) / rel
        target = SYSTEM_ROOT + str(Path(directory) / 'host' / p.name)
        tmp = p.with_name(p.name + '.dyld-cache-link')
        if tmp.is_symlink() or tmp.exists():
            tmp.unlink()
        os.symlink(target, tmp)
        os.replace(tmp, p)
        out.append({'path': str(p), 'target': target})
    return out


def _install_name(path):
    """LC_ID_DYLIB of a thin 64-bit Mach-O dylib, else None."""
    with open(path, 'rb') as f:
        head = f.read(32)
        if len(head) < 32 or head[:4] != MACHO[0] or struct.unpack_from('<I', head, 12)[0] != 6:
            return None
        ncmds, size = struct.unpack_from('<II', head, 16)
        cmds = f.read(size)
    off = 0
    for _ in range(ncmds):
        if off + 8 > len(cmds):
            return None
        cmd, cmdsize = struct.unpack_from('<II', cmds, off)
        if cmd == 0xd and cmdsize >= 12:   # LC_ID_DYLIB
            name_off = struct.unpack_from('<I', cmds, off + 8)[0]
            return cmds[off + name_off:off + cmdsize].split(b'\0', 1)[0].decode()
        off += cmdsize
    return None


def _input_tree(view_root, input_dir):
    """The builder's -root: a copy of every Mach-O image the launch's view resolves to, each at its install name, with
    every other view path to it a symlink to that name, as in the runtime. Sources are never linked or modified (a hard
    link changes their link count and ctime, which the view and base-layer integrity checks rightly treat as tampering).
    Each copy is taken from one open descriptor whose identity (device, inode, size, mtime, ctime) is the same before
    and after the copy; that identity is what dyld_sim will find at the path, and is returned for rebinding. Copies are
    0555: the builder only considers executable framework binaries. The view is walked where the launch mounts it (its
    relative links resolve only there). Returns ({install name: (st_dev, st_ino, int mtime)}, [(view path, install name)],
    {install name: (st_dev, st_ino, st_size, st_mtime_ns, st_ctime_ns)})."""
    view_root = Path(view_root)
    input_dir = Path(input_dir)
    input_dir.mkdir(mode=0o700, exist_ok=True)
    images, aliases = {}, []

    def walk(d, ancestors):
        try:
            entries = sorted(os.scandir(d), key=lambda e: e.name)
        except (FileNotFoundError, NotADirectoryError, PermissionError):
            return
        for e in entries:
            p = Path(e.path)
            try:
                if e.is_dir(follow_symlinks=True):
                    real = os.path.realpath(p)
                    if real not in ancestors:   # cycle protection only: aliases of one directory are all walked
                        walk(p, ancestors | {real})
                    continue
                s = p.stat()
                if not stat.S_ISREG(s.st_mode) or s.st_size < 4096:
                    continue
                with p.open('rb') as f:
                    if f.read(4) not in MACHO:
                        continue
                rel = '/' + str(p.relative_to(view_root))
                name = _install_name(p) or rel
                if name not in images:
                    if name != rel and not (view_root / name.lstrip('/')).exists():
                        name = rel   # an install name with no file in the view: keep the image where it is
                    images.setdefault(name, None)
                if rel != name:
                    aliases.append((rel, name))
            except (FileNotFoundError, NotADirectoryError):
                continue

    for top in ('usr/lib', 'System/Library'):
        walk(view_root / top, {os.path.realpath(view_root / top)})
    identities, full = {}, {}
    for name in images:
        out = input_dir / name.lstrip('/')
        out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(view_root / name.lstrip('/'), os.O_RDONLY | os.O_CLOEXEC)
        try:
            before = os.fstat(fd)
            with os.fdopen(os.dup(fd), 'rb') as f, open(out, 'xb') as w:
                shutil.copyfileobj(f, w, 1 << 20)
            after = os.fstat(fd)
        finally:
            os.close(fd)
        ident = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
        if ident(before) != ident(after) or out.stat().st_size != before.st_size:
            raise ValueError('view image changed while it was copied: ' + name)
        out.chmod(0o555)
        identities[name] = (before.st_dev, before.st_ino, int(before.st_mtime))
        full[name] = ident(before)
    for rel, name in aliases:
        out = input_dir / rel.lstrip('/')
        if out.exists() or out.is_symlink():
            continue
        out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.symlink(os.path.relpath(input_dir / name.lstrip('/'), out.parent), out)
    return identities, aliases, full


def _file_sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


LINEAGE_ENV = 'FROSTLINE_DYLD_CARRY_LINEAGE'   # lab 3 v73 (L3-0382): '0' = always walk the view for aliases
CARRY_ENV = 'FROSTLINE_DYLD_CARRY'   # lab 3 v72 (L3-0376): '0' = never carry a generation forward (always build)


def _view_links(view_root, targets):
    """Every view path under usr/lib and System/Library (the tree _input_tree walks: directory links followed, cycles cut)
    whose file has one of the (st_dev, st_ino, int mtime) identities in targets: a path with the identity of an image's file
    is a path to that very file, which is what _input_tree's alias filter keeps. Cycles are cut by directory identity (the
    same directory as its realpath); a regular file is ruled out by its directory-entry inode without a stat, a link is
    stat()ed once; the top-level subtrees are walked on threads (stat releases the GIL)."""
    from concurrent.futures import ThreadPoolExecutor
    view_root = Path(view_root)
    found = []
    inodes = {ino for _, ino, _ in targets}

    def entries(d):
        try:
            return sorted(os.scandir(d), key=lambda e: e.name)
        except (FileNotFoundError, NotADirectoryError, PermissionError):
            return []

    def step(e, dev, ancestors, jobs):
        """one directory entry: a directory to descend into goes to jobs as (path, dev, ancestors); a file is checked."""
        try:
            if e.is_symlink():
                s = os.stat(e.path)
                if stat.S_ISDIR(s.st_mode):
                    key = (s.st_dev, s.st_ino)
                    if key not in ancestors:
                        jobs.append((e.path, s.st_dev, ancestors | {key}))
                    return
            elif e.is_dir(follow_symlinks=False):
                key = (dev, e.inode())
                if key not in ancestors:
                    jobs.append((e.path, dev, ancestors | {key}))
                return
            elif e.inode() not in inodes:
                return
            else:
                s = os.stat(e.path)
        except (FileNotFoundError, NotADirectoryError):
            return
        if stat.S_ISREG(s.st_mode) and (s.st_dev, s.st_ino, int(s.st_mtime)) in targets:
            found.append(('/' + os.path.relpath(e.path, view_root), targets[(s.st_dev, s.st_ino, int(s.st_mtime))]))

    def walk(d, dev, ancestors):
        jobs = []
        for e in entries(d):
            step(e, dev, ancestors, jobs)
        for job in jobs:
            walk(*job)

    tops = []
    for top in ('usr/lib', 'System/Library'):
        root = view_root / top
        try:
            s = os.stat(root)
        except FileNotFoundError:
            continue
        for e in entries(root):
            step(e, s.st_dev, {(s.st_dev, s.st_ino)}, tops)
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda j: walk(*j), tops))
    return found


def _trie_names(directory):
    """The install names and alias paths in a generation's dylib path trie."""
    import mmap
    path = Path(directory) / BASE
    with open(path, 'rb') as f:
        mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        try:
            trie_addr, trie_size = struct.unpack_from('<QQ', mm, 0x108)
        finally:
            mm.close()
    for p in [path] + sorted(Path(directory).glob(BASE + '.[0-9][0-9]')):
        with open(p, 'rb') as g:
            sub = mmap.mmap(g.fileno(), 0, access=mmap.ACCESS_READ)
            try:
                so, sc = struct.unpack_from('<II', sub, 16)
                for i in range(sc):
                    a, size, off, _, _ = struct.unpack_from('<QQQII', sub, so + 32 * i)
                    if a <= trie_addr < a + size:
                        return set(_trie_parse(bytes(sub[off + trie_addr - a:off + trie_addr - a + trie_size])))
            finally:
                sub.close()
    raise ValueError('cache path trie not found')


def _carry_check(directory, receipt, view_root, protection, writable_roots, lineage=None):
    """None when the generation in directory is exactly what a build for view_root would produce, else the reason.
    A build's bytes depend on the view only through the images it caches (copied by content, identity rebound to the view
    file) and the alias paths it adds to the trie. So: every cached image's view file is the same file (device, inode,
    size, mtime_ns; only ctime may differ: a new view's hard links bump the shared inode's ctime), dyld_sim's own identity
    test passes for every image, and the view's alias paths to cached images are exactly the trie's aliases."""
    for d in (directory, directory / 'host'):
        problem = protection(d, writable_roots)
        if problem:
            return problem
    if not _owned_read_only(directory / 'receipt.json'):
        return 'unprotected receipt'
    view_root = Path(view_root)
    ids = receipt.get('identities') or {}
    digests = receipt.get('digests') or {}
    full, rebind = {}, {}
    timing, t0 = {}, time.monotonic()
    for name, ident in ids.items():
        try:
            s = os.stat(view_root / name.lstrip('/'))
        except FileNotFoundError:
            return 'cached image left the view: ' + name
        if [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns] != list(ident[:4]):
            # another file: acceptable only as a copy of the very bytes the generation cached (then its identity is rebound)
            if s.st_size != ident[2] or name not in digests:
                return 'cached image file differs: ' + name
            if _file_sha256(view_root / name.lstrip('/')) != digests[name]:
                return 'cached image content differs: ' + name
            rebind[name] = (s.st_dev, s.st_ino, int(s.st_mtime))
        full[name] = [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]
    timing['images_s'] = round(time.monotonic() - t0, 2)
    rows = image_table(directory / BASE)
    if len(rows) != receipt.get('images'):
        return 'image count differs from the receipt'
    problems, _, _ = identity_problems([r for r in rows if r[0] not in rebind], view_root, directory / 'host')
    timing['table_s'] = round(time.monotonic() - t0 - timing['images_s'], 2)
    if problems:
        return 'image identity differs: %s: %s' % problems[0]
    cached = {name: (full[name][0], full[name][1], int(full[name][3] // 1000000000)) for name in full}
    targets = {v: k for k, v in cached.items()}
    entries = _trie_names(directory)
    old = sorted([a, n] for a, n in receipt.get('aliases', []))
    native = entries - {a for a, _ in old}
    # lab 3 v73 (L3-0382): the view was built from the very view this generation was made for (built, or carried and checked),
    # and its recorded delta from it holds no directory or link change, no file shared with the runtime and no copy at a cached
    # image's path: then this walk would find exactly that view's aliases, which are the generation's. Kill switch
    # FROSTLINE_DYLD_CARRY_LINEAGE=0.
    lin = lineage or {}
    if lin and os.environ.get(LINEAGE_ENV, '1') != '0' and lin.get('donor') == (receipt.get('generation') or {}).get('view') \
            and lin.get('same_runtime') and lin.get('structure') == 0 and lin.get('hard') == 0 \
            and lin.get('files_n') == len(lin.get('files') or []) \
            and not {f.lstrip('/') for f in lin.get('files') or []} & {n.lstrip('/') for n in ids}:
        timing.update(links_s=0.0, aliases='lineage:' + lin['donor'][:12])
        return None, full, rebind, timing
    t_links = time.monotonic()
    found = _view_links(view_root, targets)
    timing['links_s'] = round(time.monotonic() - t_links, 2)
    new = sorted([a, n] for a, n in set(found) if a != n and a not in native and n in entries)
    if new != old:
        extra = [x for x in new if x not in old][:1] or [x for x in old if x not in new][:1]
        return 'alias paths differ: %s' % (extra,)
    return None, full, rebind, timing


def carry(root, gen, sha, protection, writable_roots, view_root, log=None, lineage=None):
    """Publish gen by carrying forward an existing generation with the same runtime and builder inputs
    that is exactly what a build for this launch's view would produce
    (_carry_check). Its cache files are hard-linked (same bytes, same digests), the host copies are copied and re-hashed, and
    the receipt names gen with the view's current full identities. A kit update that changes only runtime additions (the
    usual fix) gives a new view key and so a new generation key, but caches none of the changed files: before this, the first
    launch after it ran without the cache (MEASURED lab 3 v71: MapTiles56 117 s, Toga failed) and a 2.5-4 min build followed.
    Returns the record; raises ValueError (the caller keeps today's path: launch uncached, build in the background)."""
    started = time.monotonic()
    if os.environ.get(CARRY_ENV, '1') == '0':
        raise ValueError('carry-forward off (%s=0)' % CARRY_ENV)
    root = Path(root).resolve(strict=True)
    problem = protection(root, writable_roots)
    if problem:
        raise ValueError(problem)
    remove_dead_partials(root)   # a carry or build killed mid-way (its process gone) leaves its working directory
    final = root / key(gen)
    if final.exists():
        raise ValueError('generation already present')
    same = {k: v for k, v in gen.items() if k != 'view'}
    cands = []
    for p in root.iterdir():
        if not (re.fullmatch(r'[0-9a-f]{64}', p.name) and p.is_dir()):
            continue
        try:
            r = json.loads((p / 'receipt.json').read_text())
        except (OSError, ValueError):
            continue
        g = r.get('generation') or {}
        if r.get('kind') == 'frostline-derived-dyld-cache' and 'identities' in r and {k: v for k, v in g.items() if k != 'view'} == same:
            cands.append((p.stat().st_mtime, p, r))
    if not cands:
        raise ValueError('no generation of the same runtime, host libraries, tools and generator')
    reasons = []
    for _, p, r in sorted(cands, key=lambda c: c[0], reverse=True)[:KEEP_GENERATIONS]:
        try:
            checked = _carry_check(p, r, view_root, protection, writable_roots, lineage)
        except (OSError, ValueError, struct.error) as error:
            checked = repr(error)
        if not isinstance(checked, tuple):
            reasons.append('%s: %s' % (p.name[:12], checked))
            continue
        full, rebind, timing = checked[1], checked[2], checked[3]
        t_check = time.monotonic() - started
        staging = root / ('%s.carry-%d' % (key(gen), os.getpid()))
        staging.mkdir(mode=0o700)
        try:
            (staging / 'host').mkdir(mode=0o700)
            names = sorted(f.name for f in p.iterdir() if NAME.fullmatch(f.name))
            if sorted(x['name'] for x in r['files']) != names:
                raise ValueError('cache directory holds other cache files')
            files = {x['name']: x for x in r['files']}
            for n in names:
                if rebind and n == BASE:   # the image table lives in the main file: a private copy, rebound
                    t_copy = time.monotonic()
                    shutil.copyfile(p / n, staging / n)
                    timing['copy_s'] = round(time.monotonic() - t_copy, 2)
                    rebound = _rebind(staging / n, rebind, sync=False)
                    if rebound != len(rebind):
                        raise ValueError('rebound %d of %d images' % (rebound, len(rebind)))
                    (staging / n).chmod(0o444)
                    files[n] = {'name': n, 'bytes': (staging / n).stat().st_size, 'sha256': sha(staging / n)}
                else:
                    os.link(p / n, staging / n)
            for n in HOST:   # hard links: the cache recorded these copies' identities (dyld_sim checks them)
                os.link(p / 'host' / n, staging / 'host' / n)
                if sha(staging / 'host' / n) != gen['host'][n]:
                    raise ValueError('host-support copy differs: ' + n)
            if (p / 'cache.map').is_file():
                os.link(p / 'cache.map', staging / 'cache.map')
            receipt = dict(r, generation=gen, identities=full, created=time.time(), files=[files[n] for n in sorted(files)],
                           carried={'from': p.name, 'from_view': (r.get('generation') or {}).get('view'), 'check_s': round(t_check, 2),
                                    'rebound': sorted(rebind),
                                    'rule': 'same runtime, host libraries, tools, generator; cached images (same file, or a copy '
                                            'of the same bytes, rebound) and aliases unchanged'})
            (staging / 'receipt.json').write_text(json.dumps(receipt, indent=1, sort_keys=True))
            (staging / 'receipt.json').chmod(0o444)
            try:
                os.rename(staging, final)   # atomic publication
            except OSError:
                if not final.exists():
                    raise
                shutil.rmtree(staging, ignore_errors=True)   # another launch published it first
            out = {'state': 'carried', 'from': p.name, 'from_view': receipt['carried']['from_view'], 'check_s': round(t_check, 2),
                   'rebound': len(rebind), 'timing': timing,
                   'seconds': round(time.monotonic() - started, 2), 'images': r.get('images'), 'aliases': len(r.get('aliases', [])),
                   'refused': reasons}
            out['pruned'] = prune(root, final.name)
            return out
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
    raise ValueError('; '.join(reasons)[:600])


def _uleb(value):
    out = bytearray()
    while True:
        byte = value & 0x7f
        value >>= 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def _read_uleb(b, i):
    result = shift = 0
    while True:
        byte = b[i]
        i += 1
        result |= (byte & 0x7f) << shift
        shift += 7
        if byte < 0x80:
            return result, i


def _trie_parse(t):
    """{path: image index} from a dyld cache path trie (the Mach-O export-trie layout dyld's trieWalk reads)."""
    out, stack = {}, [(0, '')]
    while stack:
        off, prefix = stack.pop()
        size, i = _read_uleb(t, off)
        if size:
            out[prefix] = _read_uleb(t, i)[0]
        i += size
        count = t[i]
        i += 1
        for _ in range(count):
            end = t.index(0, i)
            edge = t[i:end].decode()
            child, i = _read_uleb(t, end + 1)
            stack.append((child, prefix + edge))
    return out


def _trie_build(entries):
    """The trie dyld's trieWalk reads for {path: index}: compressed edges, ULEB terminal payload, offsets fixed point."""
    class Node:
        __slots__ = ('children', 'value', 'offset')

        def __init__(self):
            self.children, self.value, self.offset = [], None, 0
    root = Node()
    for path, value in sorted(entries.items()):
        node, rest = root, path
        while True:
            if not rest:
                node.value = value
                break
            for i, (edge, child) in enumerate(node.children):
                k = len(os.path.commonprefix([edge, rest]))
                if not k:
                    continue
                if k < len(edge):   # split the edge
                    mid = Node()
                    mid.children = [[edge[k:], child]]
                    node.children[i] = [edge[:k], mid]
                    child = mid
                node, rest = child, rest[k:]
                break
            else:
                leaf = Node()
                node.children.append([rest, leaf])
                node, rest = leaf, ''
    order, queue = [], [root]
    while queue:
        node = queue.pop(0)
        order.append(node)
        if len(node.children) > 255:
            raise ValueError('trie node has more than 255 children')
        queue.extend(child for _, child in node.children)

    def encode(node):
        payload = _uleb(node.value) if node.value is not None else b''
        body = bytearray(_uleb(len(payload)) + payload + bytes([len(node.children)]))
        for edge, child in node.children:
            body += edge.encode() + b'\0' + _uleb(child.offset)
        return bytes(body)
    for _ in range(64):
        offset, changed = 0, False
        for node in order:
            if node.offset != offset:
                node.offset, changed = offset, True
            offset += len(encode(node))
        if not changed:
            break
    else:
        raise ValueError('trie offsets did not converge')
    data = b''.join(encode(node) for node in order)
    if _trie_parse(data) != entries:
        raise ValueError('rebuilt trie does not round-trip')
    return data


def _refresh_code_directory(mm, pages4k):
    """Renew the cache file's CodeDirectory page hashes over the given 4 KiB pages."""
    cs, cs_size = struct.unpack_from('<QQ', mm, 40)
    if not cs or not cs_size:
        return
    magic, _, blobs = struct.unpack_from('>III', mm, cs)
    if magic != 0xfade0cc0:
        raise ValueError('cache code signature is not a superblob')
    for b in range(blobs):
        cd = cs + struct.unpack_from('>II', mm, cs + 12 + 8 * b)[1]
        if struct.unpack_from('>I', mm, cd)[0] != 0xfade0c02:
            continue
        hash_offset = struct.unpack_from('>I', mm, cd + 16)[0]
        code_limit = struct.unpack_from('>I', mm, cd + 32)[0]
        hash_size, hash_type, _, page_shift = struct.unpack_from('4B', mm, cd + 36)
        algorithm = {1: hashlib.sha1, 2: hashlib.sha256, 3: hashlib.sha256, 4: hashlib.sha384}[hash_type]
        page = 1 << page_shift
        limit = code_limit or cs
        for p in sorted({(c << 12) // page for c in pages4k}):
            data = mm[p * page:min(limit, (p + 1) * page)]
            slot = cd + hash_offset + p * hash_size
            mm[slot:slot + hash_size] = algorithm(data).digest()[:hash_size]


def _cache_metadata(mm, maps, *, include_dynamic=True):
    """Conservative occupied VM ranges for the locally built cache header.

    Image segments come from the builder map separately. Header references with
    no extent reserve the rest of their mapping, rather than trusting zeroes.
    """
    ranges = []
    header_size = struct.unpack_from('<I', mm, 16)[0]
    if header_size > 0x228 and any(mm[0x228:header_size]):
        raise ValueError('unsupported cache metadata header extension')
    def file_range(off, size):
        for a, n, f, _, _ in maps:
            if off < f + n and off + size > f:
                ranges.append((a + max(off, f) - f, a + min(off + size, f + n) - f))
    header = struct.unpack_from('<I', mm, 16)[0]
    file_range(0, header)
    file_range(header, len(maps) * 32)
    for pos in (0x28, 0x38, 0x48):
        file_range(*struct.unpack_from('<QQ', mm, pos))
    for pos, stride, wide in ((0x18, 32, False), (0x80, 32, True),
                              (0x138, 56, False), (0x188, 56 if header >= 0x1d0 else 24, False),
                              (0x1c0, 32, False), (0x70, 8, False), (0x200, 16, False)):
        if pos + (16 if wide else 8) <= header:
            off, count = struct.unpack_from('<QQ' if wide else '<II', mm, pos)
            file_range(off, count * stride)
    for pos in (0x90, 0xa0, 0xb0, 0xc0, 0xf8, 0x108, 0x118, 0x128,
                0x150, 0x178, 0x1a0, 0x1b0, 0x1d0, 0x1e0, 0x1f0, 0x208):
        if pos == 0x1f0 and not include_dynamic:
            continue
        if pos + 16 <= header:
            a, n = struct.unpack_from('<QQ', mm, pos)
            if pos in (0x178, 0x1d0, 0x1e0, 0x1f0):
                a += maps[0][0]  # VM offsets from this file's header
            if n:
                ranges.append((a, a + n))
    if header >= 0x228:
        file_range(*struct.unpack_from('<QQ', mm, 0x218))
    if header >= 0x140:
        so, sc = struct.unpack_from('<II', mm, 0x138)
        for i in range(sc):
            file_range(*struct.unpack_from('<QQ', mm, so + 56 * i + 24))
    # PrebuiltLoaderSet and program trie have no uint64 size partner.
    for pos in (0x148, 0x160):
        if pos + 8 <= header:
            a = struct.unpack_from('<Q', mm, pos)[0]
            for base, size, _, _, _ in maps:
                if base <= a < base + size:
                    ranges.append((a, base + size))
    return ranges


def _expanded_signature(mm, new_limit):
    """Resize an ad-hoc SuperBlob's CodeDirectories, preserving old page hashes.

    Only flat, ordinary CodeDirectories are supported. Preserve the builder's
    empty requirements/CMS containers; refuse authenticated CMS, scatter and
    newer layouts instead of silently invalidating an authenticated signature.
    """
    cs, size = struct.unpack_from('<QQ', mm, 40)
    if not cs and not size:
        return b''
    if cs + size != len(mm) or new_limit >= 1 << 32:
        raise ValueError('unsupported cache signature geometry')
    magic, length, count = struct.unpack_from('>III', mm, cs)
    if magic != 0xfade0cc0 or not 12 + count * 8 <= length <= size:
        raise ValueError('invalid cache signature')
    blobs = []
    directories = 0
    for i in range(count):
        kind, off = struct.unpack_from('>II', mm, cs + 12 + i * 8)
        if not 12 + count * 8 <= off <= length - 8:
            raise ValueError('invalid cache signature blob offset')
        magic, n = struct.unpack_from('>II', mm, cs + off)
        if not 8 <= n <= length - off:
            raise ValueError('invalid cache signature blob size')
        # dyld_sim's local builder emits these even for ad-hoc caches. They
        # contain no authenticated content and must survive relocation intact.
        if ((kind == 2 and magic == 0xfade0c01 and n == 12
                and struct.unpack_from('>I', mm, cs + off + 8)[0] == 0)
                or (kind == 0x10000 and magic == 0xfade0b01 and n == 8)):
            blobs.append((kind, bytes(mm[cs + off:cs + off + n])))
            continue
        if magic != 0xfade0c02 or not off + n <= length or n < 44:
            raise ValueError('only ad-hoc cache CodeDirectories can grow')
        directories += 1
        cd = bytearray(mm[cs + off:cs + off + n])
        version, flags, hashes, ident, special, slots, limit = struct.unpack_from('>7I', cd, 8)
        width, algorithm, _, shift = struct.unpack_from('4B', cd, 36)
        if (version > 0x20400 or not flags & 2 or algorithm not in (1, 2, 3, 4)
                or width != {1: 20, 2: 32, 3: 20, 4: 48}[algorithm]
                or shift not in (12, 14) or limit != cs or cs % (1 << shift)
                or slots != cs >> shift or hashes < 44 + special * width
                or hashes + slots * width > n or any(cd[hashes + slots * width:])
                or (version >= 0x20100 and struct.unpack_from('>I', cd, 44)[0])):
            raise ValueError('unsupported cache CodeDirectory layout')
        new_slots = (new_limit + (1 << shift) - 1) >> shift
        cd = cd[:hashes + slots * width] + bytes((new_slots - slots) * width)
        struct.pack_into('>I', cd, 4, len(cd))
        struct.pack_into('>II', cd, 28, new_slots, new_limit)
        if version >= 0x20300:
            struct.pack_into('>Q', cd, 56, new_limit)
        blobs.append((kind, cd))
    if not directories:
        raise ValueError('cache has no CodeDirectory')
    result = bytearray(12 + 8 * len(blobs))
    for i, (kind, cd) in enumerate(blobs):
        struct.pack_into('>II', result, 12 + 8 * i, kind, len(result))
        result += cd
    struct.pack_into('>III', result, 0, 0xfade0cc0, len(result), len(blobs))
    return bytes(result) + bytes((-len(result)) % 16384)


def _grow_alias_trie(directory, main, data, segments):
    """Allocate after the final mapped byte, before a relocated ad-hoc signature.

    No existing mapped data moves. UUIDs/subcache offsets stay unchanged. Both
    mapping tables grow together. Simulator extent growth is separately bounded
    by the architecture allocation ceiling; other layouts retain their extent.
    The caller publishes the entire generation only after receipt hashing.
    """
    import mmap

    def write_field(mm, dirty, offset, fmt, *values):
        struct.pack_into(fmt, mm, offset, *values)
        length = struct.calcsize(fmt)
        dirty.update(range(offset >> 12, ((offset + length - 1) >> 12) + 1))

    paths = [Path(directory) / BASE] + sorted(Path(directory).glob(BASE + '.[0-9][0-9]'))
    inventory, metadata = [], []
    for path in paths:
        with path.open('rb') as f:
            with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
                off, count = struct.unpack_from('<II', mm, 16)
                rows = [struct.unpack_from('<QQQII', mm, off + 32 * i) for i in range(count)]
                metadata.extend(_cache_metadata(mm, rows, include_dynamic=(path != paths[0])))
                for i in range(count):
                    row = struct.unpack_from('<QQQII', mm, off + 32 * i)
                    inventory.append((row[0] + row[1], path, i, row))
    end, path, index, (address, size, offset, maximum, initial) = max(inventory, key=lambda x: x[0])
    reserve, capacity, slide = struct.unpack_from('<QQQ', main, 0xe0)
    growth = (len(data) + 16383) & -16384
    # sharedRegionSize is the builder's totalVMSize, not the architecture's
    # allocation ceiling (SubCache::addMainCacheHeaderInfo). For arm64
    # simulators BuilderConfig reserves 4 GiB minus 512 MiB. Keep that more
    # conservative ceiling, including on newer hosts with larger regions.
    dynamic_offset, dynamic_size = struct.unpack_from('<QQ', main, 0x1f0)
    dynamic_start = reserve + dynamic_offset
    new_capacity, new_dynamic_offset = capacity, dynamic_offset
    relocate_dynamic = dynamic_size and dynamic_start < end + growth
    if end + growth > reserve + capacity or relocate_dynamic:
        platform, flags = struct.unpack_from('<II', main, 0xd8)
        if (bytes(main[:16]) != b'dyld_v1   arm64\0' or platform != 7
                or not flags & (1 << 9) or slide != 0 or reserve != 0x180000000
                or end + dynamic_size != reserve + capacity or end % 16384
                or dynamic_size not in (0, 16384)
                or (dynamic_size and dynamic_start != end)
                or capacity + growth > 0xe0000000):
            raise ValueError('unsafe final read-only mapping growth')
        new_capacity = capacity + growth
        if dynamic_size:
            new_dynamic_offset += growth
    if dynamic_size:
        # This is anonymous runtime-created data, not bytes in any cache file.
        # Validate both its old and new locations against every other owner.
        new_dynamic_start = reserve + new_dynamic_offset
        for start in (dynamic_start, new_dynamic_start):
            if (start < reserve or start + dynamic_size > reserve + new_capacity
                    or any(a < start + dynamic_size and b > start for a, b in metadata + segments)
                    or any(row[0] < start + dynamic_size and e > start for e, _, _, row in inventory)):
                raise ValueError('unsafe cache dynamic data reservation')
        metadata.append((new_dynamic_start, new_dynamic_start + dynamic_size))
    # Validate the whole mapping inventory, not just the selected terminal row.
    previous_end = reserve
    for mapping_end, mapping_path, _, row in sorted(inventory, key=lambda x: x[3][0]):
        a, n, file_offset, _, _ = row
        if (not n or a < previous_end or mapping_end > reserve + capacity
                or file_offset + n > mapping_path.stat().st_size):
            raise ValueError('unsafe cache mapping bounds or overlap')
        previous_end = mapping_end
    if (initial != 1 or maximum != 1 or (offset + size) % 16384
            or end + growth > reserve + new_capacity
            or any(a < end + growth and b > end for a, b in segments)):
        raise ValueError('unsafe final read-only mapping growth')
    new_slide = min(slide, (reserve + new_capacity - end - growth) & -16384)
    with path.open('r+b') as f:
        st = os.fstat(f.fileno())
        if st.st_nlink != 1 or st.st_uid != os.geteuid() or path.is_symlink():
            raise ValueError('refusing to grow a shared or unowned cache file')
        with mmap.mmap(f.fileno(), 0) as mm:
            cs, cs_size = struct.unpack_from('<QQ', mm, 40)
            old_limit = offset + size
            if (cs and cs != old_limit) or (not cs and len(mm) != old_limit):
                raise ValueError('unmapped metadata follows final cache mapping')
            # Validate everything before changing either file.
            if any(a < end + growth and b > end for a, b in metadata):
                raise ValueError('cache metadata overlaps mapping growth')
            signature = _expanded_signature(mm, old_limit + growth)
            so, sc = struct.unpack_from('<II', mm, 0x138)
            matches = [so + 56 * i for i in range(sc)
                       if struct.unpack_from('<QQQ', mm, so + 56 * i) == (address, size, offset)]
            if sc and len(matches) != 1:
                raise ValueError('cache mapping tables disagree')
            if matches:
                slide_off, slide_size, flags, mp, ip = struct.unpack_from('<QQQII', mm, matches[0] + 24)
                if slide_off or slide_size or flags & ~32 or (mp, ip) != (maximum, initial):
                    raise ValueError('final read-only mapping has slide info or unsupported flags')
            mo = struct.unpack_from('<I', mm, 16)[0] + index * 32
            dirty = set(range(old_limit >> 12, (old_limit + growth) >> 12))
            mm.resize(old_limit + growth + len(signature))
            mm[old_limit:old_limit + growth] = data + bytes(growth - len(data))
            if signature:
                mm[old_limit + growth:] = signature
                write_field(mm, dirty, 40, '<QQ', old_limit + growth, len(signature))
            write_field(mm, dirty, mo + 8, '<Q', size + growth)
            if matches:
                write_field(mm, dirty, matches[0] + 8, '<Q', size + growth)
            if path == paths[0]:
                write_field(mm, dirty, 0xe8, '<QQ', new_capacity, new_slide)
                write_field(mm, dirty, 0x1f0, '<Q', new_dynamic_offset)
                write_field(mm, dirty, 0x108, '<QQ', end, len(data))
            _refresh_code_directory(mm, dirty)
            mm.flush()
    if path != paths[0]:
        dirty = set()
        write_field(main, dirty, 0xe8, '<QQ', new_capacity, new_slide)
        write_field(main, dirty, 0x1f0, '<Q', new_dynamic_offset)
        write_field(main, dirty, 0x108, '<QQ', end, len(data))
        _refresh_code_directory(main, dirty)
        main.flush()


def _add_aliases(directory, aliases, map_path):
    """Add genuine runtime alias paths (symlinks to a cached image's install name, e.g. /usr/lib/swift/libswiftNetwork.dylib
    -> Network.framework/Network) to the cache's dylib path trie. A locally built simulator cache has none: on a Mac dyld
    resolves such a symlink with realpath() inside the runtime root (Loader.cpp "symlink redirecting to dylib in cache"),
    but the resource view is a link farm whose realpaths leave the root, so dyld loaded a second, on-disk Network beside the
    cached one and Swift conformance lookups failed (MEASURED). dyld still checks the alias path's own device, inode and
    mtime against the image's. The rebuilt trie goes to zero padding at the end of a read-only mapping that no image
    segment or cache metadata covers; if none fits, extend the final read-only mapping
    within the supported VM allocation bounds, moving the simulator dynamic-data
    reservation when necessary, with new signature storage. The header names the final trie. Returns the [alias, install name] pairs added."""
    import mmap
    path = Path(directory) / BASE
    segments = []
    if map_path and Path(map_path).is_file():
        for line in Path(map_path).read_text().splitlines():
            parts = line.split()
            if len(parts) >= 4 and parts[0].startswith('__') and parts[2] == '->':
                segments.append((int(parts[1], 16), int(parts[3], 16)))
    with open(path, 'r+b') as f:
        if (os.fstat(f.fileno()).st_nlink != 1 or os.fstat(f.fileno()).st_uid != os.geteuid()
                or path.is_symlink()):
            raise ValueError('refusing to write a shared or unowned cache file: ' + str(path))
        mm = mmap.mmap(f.fileno(), 0)
        try:
            trie_addr, trie_size = struct.unpack_from('<QQ', mm, 0x108)
            mapping_offset, mapping_count = struct.unpack_from('<II', mm, 16)
            maps = [struct.unpack_from('<QQQII', mm, mapping_offset + 32 * i) for i in range(mapping_count)]
            # the trie may live in a sub-cache file
            trie = None
            metadata = []
            for p in [path] + sorted(Path(directory).glob(BASE + '.[0-9][0-9]')):
                with open(p, 'rb') as g:
                    sub = mmap.mmap(g.fileno(), 0, access=mmap.ACCESS_READ)
                    so, sc = struct.unpack_from('<II', sub, 16)
                    submaps = [struct.unpack_from('<QQQII', sub, so + 32 * i) for i in range(sc)]
                    metadata.extend(_cache_metadata(sub, submaps))
                    for i in range(sc):
                        a, size, off, _, _ = struct.unpack_from('<QQQII', sub, so + 32 * i)
                        if a <= trie_addr < a + size:
                            trie = bytes(sub[off + trie_addr - a:off + trie_addr - a + trie_size])
                    sub.close()
            if trie is None:
                raise ValueError('cache path trie not found')
            entries = _trie_parse(trie)
            added = []
            for alias, name in aliases:
                if alias not in entries and name in entries:
                    entries[alias] = entries[name]
                    added.append([alias, name])
            if not added:
                return added
            data = _trie_build(entries)
            cs = struct.unpack_from('<Q', mm, 40)[0]
            _expanded_signature(mm, cs)  # preflight main signature before any subcache write
            occupied = segments + metadata
            if not segments:
                raise ValueError('builder image map required for alias placement')
            for address, size, offset, max_prot, init_prot in maps:
                if init_prot != 1:   # read-only data mappings only
                    continue
                zero = 0
                while zero < size and mm[offset + size - zero - 4096:offset + size - zero] == bytes(4096):
                    zero += 4096
                start = address + size - zero + 4096   # keep a page of distance from the last used byte
                if start + len(data) > address + size:
                    continue
                if any(a < address + size and b > start for a, b in occupied):
                    continue
                foff = offset + (start - address)
                mm[foff:foff + len(data)] = data
                struct.pack_into('<QQ', mm, 0x108, start, len(data))
                pages = {0x108 >> 12} | set(range(foff >> 12, ((foff + len(data) - 1) >> 12) + 1))
                _refresh_code_directory(mm, pages)
                mm.flush()
                return added
            _grow_alias_trie(directory, mm, data, segments)
            return added
        finally:
            mm.close()


def _rebind(cache_path, identities, sync=True):
    """Record, for every image copied from the view, the identity of the view file it is a copy of (the builder
    recorded the copy's), and renew the cache's CodeDirectory page hashes over the changed pages. Returns the count."""
    import mmap
    changed, n = set(), 0
    with open(cache_path, 'r+b') as f:
        if os.fstat(f.fileno()).st_nlink != 1:   # lab 3 v75 (L3-0385): never write a file another generation shares
            raise ValueError('refusing to write a shared cache file in place: ' + str(cache_path))
        mm = mmap.mmap(f.fileno(), 0)
        try:
            offset, count = struct.unpack_from('<II', mm, 0x1c0)
            for i in range(count):
                e = offset + 32 * i
                path_offset = struct.unpack_from('<I', mm, e + 24)[0]
                name = mm[path_offset:mm.find(b'\0', path_offset)].decode()
                if name in identities:
                    _, inode, mtime = identities[name]
                    struct.pack_into('<QQ', mm, e + 8, mtime, inode)
                    changed.update(range((e + 8) >> 12, ((e + 23) >> 12) + 1))
                    n += 1
            _refresh_code_directory(mm, changed)
            if sync:   # lab 3 v72: a carry skips the msync (2.8 GB of fresh copy written back first: MEASURED ~20 s); its
                mm.flush()   # receipt digest, checked at every admission, refuses a file a crash left torn
        finally:
            mm.close()
    return n


def _capped(cmd, env, out_path, timeout, limits=None):
    count = 0
    with open(out_path, 'wb') as out:
        proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True,
                                stdin=subprocess.DEVNULL, preexec_fn=limits)
        deadline = time.monotonic() + timeout
        os.set_blocking(proc.stdout.fileno(), False)
        while True:
            try:
                chunk = proc.stdout.read(1 << 16)
            except BlockingIOError:
                chunk = None
            if chunk:
                keep = max(0, LOG_CAP - count)
                out.write(chunk[:keep])
                count += len(chunk)
                continue
            if chunk == b'' or proc.poll() is not None:
                rest = proc.stdout.read() or b''
                out.write(rest[:max(0, LOG_CAP - count)])
                count += len(rest)
                break
            if time.monotonic() > deadline:
                os.killpg(proc.pid, 15)
                try:
                    proc.wait(10)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, 9)
                break
            time.sleep(0.05)
        rc = proc.wait()
        if count > LOG_CAP:
            out.write(b'\nLOG_TRUNCATED\n')
    return rc, count


def generate(root, gen, sha, protection, writable_roots, prefix, view_root, tools_dir, mldr, env, log):
    """Builds the generation in the live prefix (darlingserver running), verifies and publishes it atomically.
    Returns the record; raises on failure (the caller launches without a cache). The prefix's host-support
    libraries are left linked to the published copies, which are byte-identical to the prefix's own."""
    started = time.monotonic()
    root = Path(root)
    root.mkdir(mode=0o700, exist_ok=True)
    problem = protection(root, writable_roots)
    if problem:
        raise ValueError(problem)
    final = root / key(gen)
    if final.exists():
        raise ValueError('generation already present')
    remove_dead_partials(root)   # lab 3 v82 (L3-0405)
    staging = root / ('%s.staging-%d' % (key(gen), os.getpid()))
    staging.mkdir(mode=0o700)
    try:
        host = staging / 'host'
        host.mkdir(mode=0o700)
        for rel in HOST_REL:
            src = Path(prefix) / rel
            if src.is_symlink():
                raise ValueError('prefix host-support library is already a link')
            shutil.copyfile(src, host / src.name)
            (host / src.name).chmod(0o444)
            if sha(host / src.name) != gen['host'][src.name]:
                raise ValueError('host-support copy differs from the core: ' + src.name)
        identities, view_aliases, full = _input_tree(view_root, staging / 'input')
        link_host(prefix, staging)
        out = staging / 'out'
        out.mkdir(mode=0o700)
        tools_dir = Path(tools_dir)
        cmd = [str(mldr), str(tools_dir / TOOLS[0]), '-root', SYSTEM_ROOT + str(staging / 'input'),
               '-cache_dir', SYSTEM_ROOT + str(out), '-dylib_order_file', SYSTEM_ROOT + str(tools_dir / TOOLS[1]),
               '-dirty_data_order_file', SYSTEM_ROOT + str(tools_dir / TOOLS[2]), '-arch', 'arm64', '-force']
        benv = {k: v for k, v in env.items() if not k.startswith(('DYLD_INSERT', 'LINUX_', 'FROSTLINE_', 'DARLING_TRACE'))}
        benv.pop('XPC_SERVICE_NAME', None)
        benv.update(OS_ACTIVITY_MODE='disable', DYLD_SHARED_REGION='avoid')

        def limits():   # the builder alone; darlingserver's limit is unchanged
            import resource
            resource.setrlimit(resource.RLIMIT_NOFILE, (8192, 8192))
        rc, logged = _capped(cmd, benv, log, BUILD_SECONDS, limits)
        built = time.monotonic()
        if rc != 0:
            raise ValueError('builder exited %s (log %s)' % (rc, log))
        for p in out.iterdir():
            if NAME.fullmatch(p.name):
                os.rename(p, staging / p.name)
        if not (staging / BASE).is_file():
            raise ValueError('builder produced no cache')
        rebound = _rebind(staging / BASE, identities)
        # aliases dyld_sim can take from the cache: the alias path resolves to the very file the image was copied from
        aliases = sorted((alias, name) for alias, name in set(view_aliases)
                         if name in identities and _identity(Path(view_root) / alias.lstrip('/')) == identities[name])
        added = _add_aliases(staging, aliases, out / (BASE + '.map'))
        rows = image_table(staging / BASE)
        problems, matched, absent = identity_problems(rows, view_root, host)
        if problems:
            raise ValueError('generated cache does not match the view: %s: %s' % problems[0])
        # lab 3 v72 (L3-0376): each cached image's content digest (its input copy), so a later carry can accept a view whose
        # file for it is another copy of the same bytes (the view copies some images per build: UIKitCore, CoreUI, ...)
        digests = {name: _file_sha256(staging / 'input' / name.lstrip('/')) for name, _, _ in rows
                   if name in full and (staging / 'input' / name.lstrip('/')).is_file()}
        files = []
        for p in sorted(staging.iterdir()):
            if NAME.fullmatch(p.name):
                p.chmod(0o444)
                files.append({'name': p.name, 'bytes': p.stat().st_size, 'sha256': sha(p)})
        receipt = {'kind': 'frostline-derived-dyld-cache', 'generation': gen, 'files': files, 'images': len(rows),
                   'matched': matched, 'absent': absent, 'inputs': len(identities), 'rebound': rebound,
                   'aliases': added,
                   # admission checks more than dyld_sim does (inode and mtime seconds): a replacement that reuses the inode
                   # within the same second still changes size, mtime_ns or ctime_ns
                   'identities': {name: list(full[name]) for name, _, _ in rows if name in full},
                   'digests': digests,
                   'identity_source': 'builder input copies rebound to the view files they were copied from', 'builder_rc': rc, 'log_bytes': logged,
                   'build_s': round(built - started, 1), 'created': time.time()}
        (staging / 'receipt.json').write_text(json.dumps(receipt, indent=1, sort_keys=True))
        (staging / 'receipt.json').chmod(0o444)
        shutil.rmtree(staging / 'input')
        if (out / (BASE + '.map')).is_file():   # the builder's image map: kept as evidence, not a cache file
            os.rename(out / (BASE + '.map'), staging / 'cache.map')
            (staging / 'cache.map').chmod(0o444)
        shutil.rmtree(out)
        os.rename(staging, final)   # atomic publication; host/ keeps its inodes
        link_host(prefix, final)
        receipt['pruned'] = prune(root, final.name)
        return dict(receipt, key=key(gen), directory=str(final), total_s=round(time.monotonic() - started, 1))
    except BaseException:
        # never leave the prefix linked to a directory that is about to disappear
        for rel in HOST_REL:
            p = Path(prefix) / rel
            if p.is_symlink():
                src = staging / 'host' / p.name
                tmp = p.with_name(p.name + '.restore')
                shutil.copyfile(src, tmp)
                os.replace(tmp, p)
        shutil.rmtree(staging, ignore_errors=True)
        raise
