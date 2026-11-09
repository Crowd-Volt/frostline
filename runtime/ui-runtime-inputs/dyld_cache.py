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

The generation is keyed by the runtime receipt, the resource-view key (the composed runtime, additions and base
layer it was built from), the host-support library digests and the builder/order-file digests. Outputs live in a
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

VERSION = 3
# what a generation's bytes depend on in this module (input tree, identity rebinding, alias trie): change it whenever
# generation output semantics change. Admission and prefix-link changes do not invalidate published generations.
GENERATOR = 'lab4-s10-input-copies+identity-rebind+alias-trie+full-identities-v2'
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


def generation(runtime_receipts, view_key, host_digests, tools_receipt, generator):
    """runtime_receipts: [composed runtime receipt, sealed base layer receipt]; generator: GENERATOR."""
    return {'version': VERSION, 'runtime_receipts': list(runtime_receipts), 'view': view_key,
            'host': {n: host_digests[n] for n in HOST}, 'tools': tools_receipt, 'generator': generator}


def prune(root, keep_key):
    """Derived state: keep the newest KEEP_GENERATIONS published generations (and keep_key), remove the rest."""
    root = Path(root)
    gens = sorted((p for p in root.iterdir() if re.fullmatch(r'[0-9a-f]{64}', p.name) and p.is_dir()),
                  key=lambda p: p.stat().st_mtime, reverse=True)
    removed = []
    for p in gens[KEEP_GENERATIONS:]:
        if p.name != keep_key:
            for f in p.rglob('*'):
                if f.is_file():
                    f.chmod(0o600)
            shutil.rmtree(p)
            removed.append(p.name)
    return removed


def key(gen):
    return hashlib.sha256(json.dumps(gen, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def tools(directory, sha, runtime_receipt):
    """The setup-verified builder and order files (frostline setup --runtime-tools): their receipt binds them to
    the sealed base layer's receipt and the pinned manifest digests. Returns the receipt digest or raises ValueError."""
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
    return sha(d / 'receipt.json')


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


ADMISSION_VERDICT_VERSION = 1


def _receipt_identity(p):
    s = os.lstat(p)
    return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]


def _verdict_path(verdict_dir, gen_key):
    return Path(verdict_dir) / ('dyld-admission-%s.json' % gen_key)


def admit(root, gen, sha, protection, writable_roots, view_root, view_binding=None, verdict_dir=None):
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
    for row in receipt['files']:
        p = directory / row['name']
        if not _owned_read_only(p) or p.stat().st_size != row['bytes'] or sha(p) != row['sha256']:
            raise ValueError('cache output differs: ' + row['name'])
    host = directory / 'host'
    t_prot = time.monotonic()
    problem = protection(host, writable_roots)
    timing['protection_s'] = round(timing['protection_s'] + time.monotonic() - t_prot, 4)
    if problem:
        raise ValueError(problem)
    for n in HOST:
        p = host / n
        if not _owned_read_only(p) or sha(p) != gen['host'][n]:
            raise ValueError('host-support copy differs: ' + n)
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
    for name, ident in receipt.get('identities', {}).items():
        try:
            s = os.stat(Path(view_root) / name.lstrip('/'))
        except FileNotFoundError:
            continue
        if [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns] != ident:
            raise ValueError('image file changed since generation: ' + name)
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
    if bound is not None:   # L4-0090: record this full admission for the same view generation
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


def _add_aliases(directory, aliases, map_path):
    """Add genuine runtime alias paths (symlinks to a cached image's install name, e.g. /usr/lib/swift/libswiftNetwork.dylib
    -> Network.framework/Network) to the cache's dylib path trie. A locally built simulator cache has none: on a Mac dyld
    resolves such a symlink with realpath() inside the runtime root (Loader.cpp "symlink redirecting to dylib in cache"),
    but the resource view is a link farm whose realpaths leave the root, so dyld loaded a second, on-disk Network beside the
    cached one and Swift conformance lookups failed (MEASURED). dyld still checks the alias path's own device, inode and
    mtime against the image's. The rebuilt trie goes to zero padding at the end of a read-only mapping that no image
    segment covers; the header names it. Returns the [alias, install name] pairs added."""
    import mmap
    path = Path(directory) / BASE
    segments = []
    if map_path and Path(map_path).is_file():
        for line in Path(map_path).read_text().splitlines():
            parts = line.split()
            if len(parts) >= 4 and parts[0].startswith('__') and parts[2] == '->':
                segments.append((int(parts[1], 16), int(parts[3], 16)))
    with open(path, 'r+b') as f:
        mm = mmap.mmap(f.fileno(), 0)
        try:
            trie_addr, trie_size = struct.unpack_from('<QQ', mm, 0x108)
            mapping_offset, mapping_count = struct.unpack_from('<II', mm, 16)
            maps = [struct.unpack_from('<QQQII', mm, mapping_offset + 32 * i) for i in range(mapping_count)]
            # the trie may live in a sub-cache file
            trie = None
            for p in [path] + sorted(Path(directory).glob(BASE + '.[0-9][0-9]')):
                with open(p, 'rb') as g:
                    sub = mmap.mmap(g.fileno(), 0, access=mmap.ACCESS_READ)
                    so, sc = struct.unpack_from('<II', sub, 16)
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
            for address, size, offset, max_prot, init_prot in maps:
                if init_prot != 1:   # read-only data mappings only
                    continue
                zero = 0
                while zero < size and mm[offset + size - zero - 4096:offset + size - zero] == bytes(4096):
                    zero += 4096
                start = address + size - zero + 4096   # keep a page of distance from the last used byte
                if start + len(data) > address + size:
                    continue
                if any(a < address + size and b > start for a, b in segments):
                    continue
                foff = offset + (start - address)
                mm[foff:foff + len(data)] = data
                struct.pack_into('<QQ', mm, 0x108, start, len(data))
                pages = {0x108 >> 12} | set(range(foff >> 12, ((foff + len(data) - 1) >> 12) + 1))
                _refresh_code_directory(mm, pages)
                mm.flush()
                return added
            raise ValueError('no read-only padding large enough for the path trie with aliases')
        finally:
            mm.close()


def _rebind(cache_path, identities):
    """Record, for every image copied from the view, the identity of the view file it is a copy of (the builder
    recorded the copy's), and renew the cache's CodeDirectory page hashes over the changed pages. Returns the count."""
    import mmap
    changed, n = set(), 0
    with open(cache_path, 'r+b') as f:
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
            mm.flush()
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
