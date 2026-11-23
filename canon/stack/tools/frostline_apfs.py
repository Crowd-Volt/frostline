#!/usr/bin/env python3
"""frostline_apfs.py (canon4.26 goal 4): the runtime DMG's APFS volume without the DMG on disk.

Two halves:

  layout (made once, from a DMG, by `frostline_apfs.py make-layout DMG OUT`): the structural map of Apple's 23F77 runtime
  DMG: the UDIF chunk table (offset, length, codec, output sectors, CRC-32 of each compressed chunk), the APFS
  container's place in the decoded disk, and for every file the setup installs (the pinned manifest's RuntimeRoot files
  and the runtime tools) the container byte ranges that hold it: its extents, or for an APFS-compressed (decmpfs) file
  the bytes of its com.apple.decmpfs xattr (inside a B-tree node) and of its resource fork. Offsets, lengths, codec
  numbers and checksums only: no Apple bytes, no names (files are numbered in pinned-manifest order).

  stream (setup): the DMG member's bytes as they leave the AppleArchive/PBZX decoder are cut into UDIF chunks, the
  chunks that carry wanted bytes are decoded on a pool, and every decoded byte range is written straight into its file
  (or, for compressed files, gathered and decoded when complete). Every file is checked against the pinned manifest
  (size, sha256) as it completes; directories, symlinks, modes and mtimes come from the manifest. Any disagreement with
  the layout (a chunk CRC, a decoded size, a file hash, the DMG's own block map at its end) raises LayoutMismatch: the
  caller discards the tree and runs the DMG path. A wrong tree is never published.
"""
import bisect
import collections
import hashlib
import heapq
import json
import lzma
import os
import plistlib
import queue
import stat
import struct
import sys
import threading
import time
import zlib

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
from frostline_extract import _macho_kind  # noqa: E402

SECTOR = 512
BIG = 32 << 20          # files above this are written piece by piece as they arrive (frostline_extract's threshold)
LAYOUT_KIND = 'frostline-apfs-layout'
LAYOUT_VERSION = 1

# UDIF chunk codecs
UDIF_ZERO = (0x00000000, 0x00000002)
UDIF_RAW = 0x00000001
UDIF_ADC = 0x80000004
UDIF_ZLIB = 0x80000005
UDIF_BZ2 = 0x80000006
UDIF_LZFSE = 0x80000007
UDIF_LZMA = 0x80000008
UDIF_COMMENT = 0x7ffffffe
UDIF_END = 0xffffffff


class LayoutError(Exception):
    pass


class LayoutMismatch(LayoutError):
    """The stream disagrees with the pinned layout: the tree is discarded and setup takes the DMG path."""


# ------------------------------------------------------------------------------------------------------ UDIF

def parse_koly(b):
    if len(b) != 512 or b[:4] != b'koly':
        raise LayoutError('no UDIF koly trailer')
    v = struct.unpack('>4sIIIQQQQQIIQQ', b[:4 + 4 * 3 + 8 * 5 + 4 * 2 + 16])  # up to segment id (uuid as 2 Q)
    data_fork_off, data_fork_len = v[5], v[6]
    xml_off, xml_len = struct.unpack('>QQ', b[0xd8:0xe8])
    sectors = struct.unpack('>Q', b[0x1ec:0x1f4])[0]
    return {'data_fork_offset': data_fork_off, 'data_fork_length': data_fork_len, 'xml_offset': xml_off,
            'xml_length': xml_len, 'sectors': sectors}


def parse_blkx(plist_bytes, data_fork_offset=0):
    """[(name, [chunk...])] where chunk = (type, out_sector, n_sectors, dmg_offset, dmg_length)."""
    pl = plistlib.loads(plist_bytes)
    out = []
    for e in pl['resource-fork']['blkx']:
        d = e['Data']
        if d[:4] != b'mish':
            raise LayoutError('bad mish block')
        sec0 = struct.unpack('>Q', d[8:16])[0]
        data_off = struct.unpack('>Q', d[24:32])[0]
        n = struct.unpack('>I', d[200:204])[0]
        chunks = []
        for i in range(n):
            t, _c, s, ns, co, cl = struct.unpack('>IIQQQQ', d[204 + 40 * i:244 + 40 * i])
            if t in (UDIF_END, UDIF_COMMENT):
                continue
            chunks.append((t, sec0 + s, ns, data_fork_offset + data_off + co, cl))
        out.append((e.get('Name', ''), chunks))
    return out


class Codecs:
    def __init__(self, lzfse=None):
        self.lzfse = lzfse

    def decode(self, t, data, out_len):
        if t in UDIF_ZERO:
            return bytes(out_len)
        if t == UDIF_RAW:
            out = bytes(data)
        elif t == UDIF_ZLIB:
            out = zlib.decompress(data)
        elif t == UDIF_LZFSE:
            if self.lzfse is None:
                raise LayoutError('LZFSE chunk and no decoder')
            out = self.lzfse.decode(bytes(data), out_len)
        elif t == UDIF_LZMA:
            out = lzma.decompress(data)
        elif t == UDIF_BZ2:
            import bz2
            out = bz2.decompress(data)
        else:
            raise LayoutError('UDIF codec 0x%08x not supported' % t)
        if len(out) != out_len:
            raise LayoutMismatch('UDIF chunk decoded to %d bytes, expected %d' % (len(out), out_len))
        return out


class UdifFile:
    """Random access to the decoded disk of a UDIF file (the layout tool)."""

    def __init__(self, path, codecs):
        self.f = open(path, 'rb')
        self.f.seek(-512, 2)
        self.koly = parse_koly(self.f.read(512))
        self.f.seek(self.koly['xml_offset'])
        self.plist = self.f.read(self.koly['xml_length'])
        self.parts = parse_blkx(self.plist, self.koly['data_fork_offset'])
        self.chunks = sorted((c for _, cs in self.parts for c in cs), key=lambda c: c[1])
        self.starts = [c[1] for c in self.chunks]
        self.codecs = codecs
        self.cache = collections.OrderedDict()

    def _chunk(self, i):
        if i in self.cache:
            self.cache.move_to_end(i)
            return self.cache[i]
        t, s, ns, off, ln = self.chunks[i]
        self.f.seek(off)
        out = self.codecs.decode(t, self.f.read(ln) if t not in UDIF_ZERO else b'', ns * SECTOR)
        self.cache[i] = out
        if len(self.cache) > 64:
            self.cache.popitem(last=False)
        return out

    def read(self, off, n):
        parts = []
        while n > 0:
            i = bisect.bisect_right(self.starts, off // SECTOR) - 1
            t, s, ns, _, _ = self.chunks[i]
            base = s * SECTOR
            if not base <= off < base + ns * SECTOR:
                raise LayoutError('offset %d outside the UDIF map' % off)
            d = self._chunk(i)
            take = d[off - base:off - base + n]
            parts.append(take)
            off += len(take)
            n -= len(take)
        return b''.join(parts)


# ------------------------------------------------------------------------------------------------------ APFS

J_INODE, J_XATTR, J_EXTENT_FILE, J_DREC, J_DSTREAM_ID = 3, 4, 8, 9, 6
OBJ_TYPE_MASK = 0x0000ffff
BTNODE_ROOT, BTNODE_LEAF, BTNODE_FIXED = 1, 2, 4
INO_EXT_TYPE_DSTREAM = 8
XATTR_DATA_STREAM = 1
XATTR_DATA_EMBEDDED = 2


class Apfs:
    """Read-only APFS container + one volume (the layout tool). `read(off, n)` reads the container."""

    def __init__(self, read, volume_name=None):
        self.read_raw = read
        sb = read(0, 4096)
        if sb[32:36] != b'NXSB':
            raise LayoutError('no APFS container superblock')
        self.bs = struct.unpack('<I', sb[36:40])[0]
        self.nx = self._latest_nx(sb)
        omap_oid = struct.unpack('<Q', self.nx[160:168])[0]
        self.nx_omap = self._omap_root(omap_oid)
        self.volumes = []
        for i in range(100):
            oid = struct.unpack('<Q', self.nx[184 + 8 * i:192 + 8 * i])[0]
            if oid:
                paddr = self.omap_lookup(self.nx_omap, oid)
                apsb = self.block(paddr)
                if apsb[32:36] != b'APSB':
                    raise LayoutError('volume %d: no APSB' % i)
                name = apsb[704:960].split(b'\0', 1)[0].decode('utf-8', 'replace')
                self.volumes.append((name, paddr, apsb))
        if not self.volumes:
            raise LayoutError('APFS container without volumes')
        self.vname, self.vpaddr, apsb = next((v for v in self.volumes if volume_name in (None, v[0])), self.volumes[0])
        self.apsb = apsb
        self.incompat = struct.unpack('<Q', apsb[56:64])[0]
        self.root_tree_type = struct.unpack('<I', apsb[116:120])[0]
        self.v_omap = self._omap_root(struct.unpack('<Q', apsb[128:136])[0])
        root_oid = struct.unpack('<Q', apsb[136:144])[0]
        self.fs_root = root_oid if self.root_tree_type & 0x40000000 else self.omap_lookup(self.v_omap, root_oid)
        self.fext_root = None
        if self.incompat & 0x20:   # APFS_INCOMPAT_SEALED_VOLUME: file extents live in the fext tree
            self.fext_root = struct.unpack('<Q', apsb[1032:1040])[0] or None

    def _latest_nx(self, sb0):
        desc_blocks, _ = struct.unpack('<II', sb0[104:112])
        desc_base = struct.unpack('<Q', sb0[112:120])[0]
        best = sb0
        if desc_blocks & 0x80000000 == 0:
            for i in range(desc_blocks):
                b = self.block(desc_base + i)
                if b[32:36] == b'NXSB' and struct.unpack('<Q', b[16:24])[0] > struct.unpack('<Q', best[16:24])[0]:
                    best = b
        return best

    def block(self, paddr):
        return self.read_raw(paddr * self.bs, self.bs)

    def _omap_root(self, omap_paddr):
        om = self.block(omap_paddr)
        return struct.unpack('<Q', om[48:56])[0]

    def node(self, paddr):
        b = self.block(paddr)
        flags, level, nkeys = struct.unpack('<HHI', b[32:40])
        toff, tlen = struct.unpack('<HH', b[40:44])
        kstart = 56 + toff + tlen
        vend = self.bs - (40 if flags & BTNODE_ROOT else 0)
        ents = []
        for i in range(nkeys):
            if flags & BTNODE_FIXED:
                ko, vo = struct.unpack('<HH', b[56 + toff + 4 * i:60 + toff + 4 * i])
                kl, vl = (16, 16) if flags & BTNODE_LEAF else (16, 8)
            else:
                ko, kl, vo, vl = struct.unpack('<HHHH', b[56 + toff + 8 * i:64 + toff + 8 * i])
            ents.append((kstart + ko, kl, vend - vo, vl))
        return b, flags, level, ents

    def omap_lookup(self, root, oid):
        paddr = root
        while True:
            b, flags, level, ents = self.node(paddr)
            best = None
            for ko, kl, vo, vl in ents:
                k_oid = struct.unpack('<Q', b[ko:ko + 8])[0]
                if k_oid <= oid:
                    best = (k_oid, vo)
                else:
                    break
            if best is None:
                raise LayoutError('omap: oid %d not found' % oid)
            if flags & BTNODE_LEAF:
                if best[0] != oid:
                    raise LayoutError('omap: oid %d not found' % oid)
                return struct.unpack('<Q', b[best[1] + 8:best[1] + 16])[0]
            paddr = struct.unpack('<Q', b[best[1]:best[1] + 8])[0]

    def fs_leaf_nodes(self):
        """Physical addresses of the file-system tree's leaf nodes. A sealed volume's hashed fs tree names its children
        by ids that are not in the volume's object map (MEASURED 23F77), so instead of descending, every node the
        object map holds is read and the fs-tree leaves are kept (the image is read-only and built once: one version of
        every node). Duplicate records are refused by build_index."""
        out = []
        def cb(p, b, ko, kl, vo, vl):
            flags, size, paddr = struct.unpack('<IIQ', b[vo:vo + 16])
            if flags & 8:   # OMAP_VAL_NOHEADER: the sealed fs tree's nodes (the integrity meta object has a header)
                out.append(paddr)
        self.walk(self.v_omap, False, cb)
        leaves = []
        for paddr in out:
            b = self.block(paddr)
            flags, level = struct.unpack('<HH', b[32:36])
            if flags & BTNODE_LEAF and not flags & BTNODE_FIXED and level == 0:
                leaves.append(paddr)
        return leaves

    def walk(self, root, virtual, cb):
        """Every leaf record of a B-tree in key order: cb(node_paddr, block, ko, kl, vo, vl)."""
        rb = self.block(root)
        bt_flags = struct.unpack('<I', rb[self.bs - 40:self.bs - 36])[0]
        if bt_flags & 0x10:   # BTREE_PHYSICAL: child oids are block addresses
            virtual = False
        stack = [root]
        while stack:
            p = stack.pop()
            b, flags, level, ents = self.node(p)
            if flags & BTNODE_LEAF:
                for e in ents:
                    cb(p, b, *e)
            else:
                kids = []
                for ko, kl, vo, vl in ents:
                    c = struct.unpack('<Q', b[vo:vo + 8])[0]
                    kids.append(self.omap_lookup(self.v_omap, c) if virtual else c)
                stack.extend(reversed(kids))


def build_index(fs):
    """Walk the volume's trees once: inodes, dir entries, xattrs (with their container byte offsets), extents."""
    inodes, drecs, xattrs, extents = {}, collections.defaultdict(dict), collections.defaultdict(dict), collections.defaultdict(list)
    bs = fs.bs

    def fs_rec(paddr, b, ko, kl, vo, vl):
        hdr = struct.unpack('<Q', b[ko:ko + 8])[0]
        oid, typ = hdr & 0x0fffffffffffffff, hdr >> 60
        if typ == J_INODE:
            v = b[vo:vo + vl]
            private_id = struct.unpack('<Q', v[8:16])[0]
            nlink = struct.unpack('<i', v[56:60])[0]
            mode = struct.unpack('<H', v[80:82])[0]
            usize = struct.unpack('<Q', v[84:92])[0]
            size = None
            if len(v) > 92:
                nx, _used = struct.unpack('<HH', v[92:96])
                o = 96 + 4 * nx
                for i in range(nx):
                    xt, xf, xs = struct.unpack('<BBH', v[96 + 4 * i:100 + 4 * i])
                    if xt == INO_EXT_TYPE_DSTREAM:
                        size = struct.unpack('<Q', v[o:o + 8])[0]
                    o += (xs + 7) & ~7
            bsd_flags = struct.unpack('<I', v[68:72])[0]
            if oid in inodes:
                raise LayoutError('inode %d recorded twice' % oid)
            inodes[oid] = {'private_id': private_id, 'mode': mode, 'size': size, 'usize': usize, 'nlink': nlink,
                           'bsd_flags': bsd_flags}
        elif typ == J_DREC:
            nlh = struct.unpack('<I', b[ko + 8:ko + 12])[0]
            nl = nlh & 0x3ff
            name = b[ko + 12:ko + 12 + nl].rstrip(b'\0').decode('utf-8', 'surrogateescape')
            fid = struct.unpack('<Q', b[vo:vo + 8])[0]
            drecs[oid][name] = fid
        elif typ == J_XATTR:
            nl = struct.unpack('<H', b[ko + 8:ko + 10])[0]
            name = b[ko + 10:ko + 10 + nl].rstrip(b'\0').decode('utf-8', 'surrogateescape')
            flags, xl = struct.unpack('<HH', b[vo:vo + 4])
            if flags & XATTR_DATA_EMBEDDED:
                xattrs[oid][name] = ('embedded', paddr * bs + vo + 4, xl)
            else:
                xoid = struct.unpack('<Q', b[vo + 4:vo + 12])[0]
                xsize = struct.unpack('<Q', b[vo + 12:vo + 20])[0]
                xattrs[oid][name] = ('stream', xoid, xsize)
        elif typ == J_EXTENT_FILE and fs.fext_root is None:
            la = struct.unpack('<Q', b[ko + 8:ko + 16])[0]
            lf, pb = struct.unpack('<QQ', b[vo:vo + 16])
            extents[oid].append((la, lf & 0x00ffffffffffffff, pb))

    for paddr in fs.fs_leaf_nodes():
        b, flags, level, ents = fs.node(paddr)
        for e in ents:
            fs_rec(paddr, b, *e)
    if fs.fext_root is not None:
        def fext_rec(paddr, b, ko, kl, vo, vl):
            pid, la = struct.unpack('<QQ', b[ko:ko + 16])
            lf, pb = struct.unpack('<QQ', b[vo:vo + 16])
            extents[pid].append((la, lf & 0x00ffffffffffffff, pb))
        fs.walk(fs.fext_root, False, fext_rec)
    for v in extents.values():
        v.sort()
    return inodes, drecs, xattrs, extents


def resolve_path(drecs, path, root_id=2):
    cur = root_id
    for part in [p for p in path.split('/') if p]:
        d = drecs.get(cur)
        if d is None or part not in d:
            return None
        cur = d[part]
    return cur


# ------------------------------------------------------------------------------------------------------ layout file

def _uv(out, n):
    while n >= 0x80:
        out.append((n & 0x7f) | 0x80)
        n >>= 7
    out.append(n)


def _zz(n):
    return (n << 1) ^ (n >> 63) if n >= 0 else ((-n) << 1) - 1


def _unzz(n):
    return (n >> 1) if not n & 1 else -((n + 1) >> 1)


class _Rd:
    def __init__(self, b, pos=0):
        self.b, self.pos = b, pos

    def uv(self):
        n = shift = 0
        b = self.b
        while True:
            c = b[self.pos]
            self.pos += 1
            n |= (c & 0x7f) << shift
            if c < 0x80:
                return n
            shift += 7


CHUNK = struct.Struct('<IQQQQI')   # codec, out sector, sectors, dmg offset, dmg length, crc32 of the dmg bytes


def encode_layout(header, chunks, objects, links):
    """header: JSON-able dict. chunks: [(codec, sector, n, off, len, crc)] in sector order. objects: [(file indices,
    [(container block, n blocks)])]. links: [(file index, container byte offset, length)]."""
    body = bytearray()
    body += struct.pack('<I', len(chunks))
    for c in chunks:
        body += CHUNK.pack(*c)
    _uv(body, len(objects))
    prev_end = 0
    for idxs, exts in objects:
        _uv(body, len(idxs))
        last = 0
        for i in idxs:
            _uv(body, i - last)
            last = i
        _uv(body, len(exts))
        for blk, nb in exts:
            _uv(body, _zz(blk - prev_end))
            _uv(body, nb)
            prev_end = blk + nb
    _uv(body, len(links))
    for i, off, ln in links:
        _uv(body, i)
        _uv(body, off)
        _uv(body, ln)
    h = dict(header, body_sha256=hashlib.sha256(bytes(body)).hexdigest())
    return lzma.compress(json.dumps(h, sort_keys=True).encode() + b'\n' + bytes(body), preset=9)


def decode_layout(blob):
    raw = lzma.decompress(blob)
    nl = raw.index(b'\n')
    header = json.loads(raw[:nl])
    body = raw[nl + 1:]
    if header.get('kind') != LAYOUT_KIND or header.get('version') != LAYOUT_VERSION:
        raise LayoutError('not a version %d frostline APFS layout' % LAYOUT_VERSION)
    if hashlib.sha256(body).hexdigest() != header.get('body_sha256'):
        raise LayoutError('layout body differs from its own digest')
    n = struct.unpack_from('<I', body, 0)[0]
    chunks = [CHUNK.unpack_from(body, 4 + CHUNK.size * i) for i in range(n)]
    r = _Rd(body, 4 + CHUNK.size * n)
    objects = []
    prev_end = 0
    for _ in range(r.uv()):
        idxs, last = [], 0
        for _ in range(r.uv()):
            last += r.uv()
            idxs.append(last)
        exts = []
        for _ in range(r.uv()):
            blk = prev_end + _unzz(r.uv())
            nb = r.uv()
            exts.append((blk, nb))
            prev_end = blk + nb
        objects.append((idxs, exts))
    links = [(r.uv(), r.uv(), r.uv()) for _ in range(r.uv())]
    if r.pos != len(body):
        raise LayoutError('layout body has trailing bytes')
    return header, chunks, objects, links


def manifest_rows(path):
    """(manifest sha256 over its decompressed bytes, [row dict with 'path'] in file order)."""
    digest = hashlib.sha256()
    rows = []
    with lzma.open(path, 'rb') as f:
        for line in f:
            digest.update(line)
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if 'path' in r:
                rows.append(r)
    return digest.hexdigest(), rows


def layout_targets(rows, manifest_prefix, tools_names):
    """The setup's view of the manifest: RuntimeRoot rel paths in file order (index = position, as load_manifest_mtimes
    orders them) and the runtime tools (index = len(rels) + position in tools_names)."""
    rels = [r['path'][len(manifest_prefix):] for r in rows if r['path'].startswith(manifest_prefix)]
    tools = {}
    for r in rows:
        n = r['path'].rsplit('/', 1)[-1]
        if r['path'] == manifest_prefix.rsplit('/', 2)[0] + '/' + n and n in tools_names:
            tools[n] = r
    return rels, tools


def make_layout(dmg, manifest_path, row, tools_names, lzfse, log=print):
    """The layout of `dmg` for the pinned build `row`. Every manifest file must be found with its pinned size."""
    t0 = time.monotonic()
    msha, rows = manifest_rows(manifest_path)
    if msha != row['manifest_sha256']:
        raise LayoutError('manifest differs from its pin')
    u = UdifFile(dmg, Codecs(lzfse))
    parts = [p for p in u.parts if p[0].startswith('Apple_APFS')]
    if len(parts) != 1:
        raise LayoutError('expected one Apple_APFS partition, found %d' % len(parts))
    part_off = min(c[1] for c in parts[0][1]) * SECTOR
    fs = Apfs(lambda o, n: u.read(part_off + o, n))
    inodes, drecs, xattrs, extents = build_index(fs)
    log('APFS index: %d inodes, %d dirs (%.1f s)' % (len(inodes), len(drecs), time.monotonic() - t0))
    compressed = sum(1 for v in xattrs.values() if 'com.apple.decmpfs' in v)
    if compressed:
        raise LayoutError('%d APFS-compressed files: layout v1 covers uncompressed files only' % compressed)
    bundle = row['volume_runtime_root'][:-len(row['manifest_prefix'].rstrip('/'))].rstrip('/')
    pre = row['manifest_prefix']
    rels, tools = layout_targets(rows, pre, tools_names)
    if sorted(tools) != sorted(tools_names):
        raise LayoutError('the manifest lacks the runtime tools')
    targets = [(i, pre + rel) for i, rel in enumerate(rels)] + [(len(rels) + j, tools[n]['path']) for j, n in enumerate(tools_names)]
    by_path = {r['path']: r for r in rows}
    groups = collections.OrderedDict()   # inode -> [indices]
    links = []
    sizes = {}
    n_bytes = 0
    for idx, mpath in targets:
        r = by_path[mpath]
        if r['type'] not in ('file', 'hardlink', 'symlink'):
            continue
        ino = resolve_path(drecs, bundle + '/' + mpath)
        if ino is None:
            raise LayoutError('%s not in the APFS volume' % mpath)
        node = inodes[ino]
        if r['type'] == 'symlink':
            x = xattrs.get(ino, {}).get('com.apple.fs.symlink')
            if not x or x[0] != 'embedded':
                raise LayoutError('%s: no embedded symlink xattr' % mpath)
            links.append((idx, x[1], x[2]))
            continue
        if not stat.S_ISREG(node['mode']):
            raise LayoutError('%s is not a regular file in the volume' % mpath)
        size = node['size'] or 0
        if size != r['size']:
            raise LayoutError('%s: %d bytes in the volume, pinned %d' % (mpath, size, r['size']))
        groups.setdefault(ino, []).append(idx)
        sizes[ino] = size
        n_bytes += size
    objects = []
    holes = 0
    for ino, idxs in groups.items():
        size = sizes[ino]
        if size == 0:
            objects.append((idxs, []))
            continue
        ext = extents.get(inodes[ino]['private_id'], [])
        pos, exts = 0, []
        for la, ln, pb in ext:
            if la >= size:
                break
            if la != pos or pb == 0:
                holes += 1
                raise LayoutError('sparse or out-of-order extent in inode %d: layout v1 has no holes' % ino)
            nb = (min(ln, size - la) + fs.bs - 1) // fs.bs
            if exts and exts[-1][0] + exts[-1][1] == pb:
                exts[-1] = (exts[-1][0], exts[-1][1] + nb)
            else:
                exts.append((pb, nb))
            pos = la + ln
        if pos < size:
            raise LayoutError('inode %d: extents cover %d of %d bytes' % (ino, pos, size))
        objects.append((idxs, exts))
    # UDIF chunks, sector order, with the CRC-32 of their bytes in the DMG
    chunks = []
    for t, sec, ns, off, ln in u.chunks:
        crc = 0
        if t not in UDIF_ZERO:
            u.f.seek(off)
            left = ln
            while left:
                b = u.f.read(min(left, 8 << 20))
                crc = zlib.crc32(b, crc)
                left -= len(b)
        chunks.append((t, sec, ns, off if t not in UDIF_ZERO else 0, ln if t not in UDIF_ZERO else 0, crc))
    data_end = max(c[3] + c[4] for c in chunks)
    header = {'kind': LAYOUT_KIND, 'version': LAYOUT_VERSION, 'build': row['build'], 'manifest_sha256': row['manifest_sha256'],
              'archive_sha256': row['archive_sha256'], 'dmg_member': row['dmg_member'], 'dmg_bytes': row['dmg_bytes'],
              'dmg_sha256': sha256_file(dmg), 'koly': u.koly, 'plist_sha256': hashlib.sha256(u.plist).hexdigest(),
              'data_end': data_end, 'partition_offset': part_off, 'block_size': fs.bs,
              'container_head_sha256': hashlib.sha256(fs.read_raw(0, fs.bs)).hexdigest(),
              'files': sum(len(o[0]) for o in objects), 'objects': len(objects), 'symlinks': len(links), 'file_bytes': n_bytes,
              'extents': sum(len(o[1]) for o in objects), 'tools': list(tools_names), 'targets': len(targets),
              'tool_pins': {n: {'size': tools[n]['size'], 'sha256': tools[n]['sha256']} for n in tools_names},
              'decmpfs_files': compressed, 'made_by': 'frostline_apfs.py make-layout', 'seconds': round(time.monotonic() - t0, 1)}
    return encode_layout(header, chunks, objects, links), header


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        while True:
            b = f.read(8 << 20)
            if not b:
                return h.hexdigest()
            h.update(b)


# ------------------------------------------------------------------------------------------------------ stream sink

class Layout:
    """A decoded layout plus the per-install indexes the sink needs."""

    def __init__(self, blob):
        self.header, self.chunks, self.objects, self.links = decode_layout(blob)
        h = self.header
        self.bs, self.part_off = h['block_size'], h['partition_offset']
        data = [c for c in self.chunks if c[0] not in UDIF_ZERO]
        for a, b in zip(data, data[1:]):
            if b[3] < a[3] + a[4]:
                raise LayoutError('layout chunks are not in DMG order')
        for a, b in zip(self.chunks, self.chunks[1:]):
            if b[1] < a[1] + a[2]:
                raise LayoutError('layout chunks overlap')

    def check_row(self, row):
        h = self.header
        for k in ('build', 'manifest_sha256', 'archive_sha256', 'dmg_member', 'dmg_bytes'):
            if h.get(k) != row.get(k):
                raise LayoutError('layout %s %r differs from the pinned %r' % (k, h.get(k), row.get(k)))


class ApfsSink:
    """Receives the DMG member's bytes in order (feed), installs every layout file under root (RuntimeRoot files) or
    tools_dir (runtime tools), checking each against the manifest as it completes. finish() checks the DMG's own block
    map against the layout and completes the tree (empty files, symlinks, directory modes and mtimes) and returns a
    report shaped like frostline_extract.extract's. Any disagreement raises LayoutMismatch (from feed or finish)."""

    def __init__(self, layout, root, tools_dir, manifest_fn, lzfse=None, pool=None, jobs=4, writers=4, log=lambda m: None,
                 progress=None, inflight_mib=768):
        from concurrent.futures import ThreadPoolExecutor
        self.own_pool = pool is None
        self.L, self.root, self.tools_dir, self.manifest_fn = layout, str(root), str(tools_dir), manifest_fn
        self.pool = pool or ThreadPoolExecutor(jobs, thread_name_prefix='apfs-udif')
        self.jobs, self.nwriters, self.log, self.progress = jobs, writers, log, progress
        self.t0 = time.monotonic()
        self.lzfse = lzfse
        self.pos = 0                      # DMG offset of the next fed byte
        self.seq = list(range(len(layout.chunks)))   # sector order == processing order
        self.si = 0                       # next chunk in self.seq to complete
        self.cur = []                     # pieces of the current data chunk
        self.cur_len = 0
        self.tail = bytearray()
        self.error = None
        self.ready = queue.Queue(maxsize=2 * jobs + 4)   # (chunk index, future or None) in sector order
        self.inflight = threading.BoundedSemaphore(inflight_mib)
        self.wq = queue.Queue()
        self.big = {}                     # object -> fd of a big file being streamed (dispatcher only)
        self.copies = []                  # heap: (manifest index, object, name) of hard-link copies not yet due
        self.frontier = -1                # highest manifest index whose first name is written or queued
        self.pdone = set()                # objects whose first name is complete on disk
        self.pcv = threading.Condition()
        self.written = 0
        self.wlock = threading.Lock()
        self.stats = {}
        self.problems = collections.defaultdict(list)
        self.census = {'thin_arm64': 0, 'thin_other': 0, 'fat_with_arm64': 0, 'fat_without_arm64': 0, 'not_macho': 0}
        self.link_text = {}
        self._index()
        self.dispatcher = threading.Thread(target=self._dispatch, daemon=True)
        self.dispatcher.start()
        self.wthreads = [threading.Thread(target=self._writer, daemon=True) for _ in range(writers)]
        for t in self.wthreads:
            t.start()

    # ---- indexes
    def _index(self):
        L = self.L
        ents = []   # (disk start, length, object or ~link, logical offset)
        for o, (idxs, exts) in enumerate(L.objects):
            lo = 0
            for blk, nb in exts:
                ents.append((L.part_off + blk * L.bs, nb * L.bs, o, lo))
                lo += nb * L.bs
        for k, (idx, off, ln) in enumerate(L.links):
            ents.append((L.part_off + off, ln, ~k, 0))
        ents.sort()
        self.ents = ents
        self.ent_starts = [e[0] for e in ents]
        wanted = []
        for t, sec, ns, off, ln, crc in L.chunks:
            a, b = sec * SECTOR, (sec + ns) * SECTOR
            i = bisect.bisect_left(self.ent_starts, b) - 1
            # wanted if any entry overlaps [a, b): entries are sorted by start and do not overlap each other
            w = False
            while i >= 0:
                s, n = ents[i][0], ents[i][1]
                if s + n > a:
                    w = True
                    break
                if s < a:
                    break
                i -= 1
            wanted.append(w)
        self.wanted = wanted
        self.left = [0] * len(L.objects)   # set once sizes are known (manifest)
        self.ocur = [0] * len(L.objects)   # next in-order logical offset
        self.osha = [None] * len(L.objects)
        self.ohead = [None] * len(L.objects)
        self.oorder = [True] * len(L.objects)
        self.oparts = [None] * len(L.objects)

    # ---- feeding (stream thread)
    def feed(self, b):
        if self.error:
            raise self.error
        mv = memoryview(b)
        L = self.L
        while len(mv):
            # zero chunks next in sector order complete at once
            while self.si < len(self.seq) and L.chunks[self.seq[self.si]][0] in UDIF_ZERO:
                self._put(self.seq[self.si], None)
                self.si += 1
            if self.si >= len(self.seq):   # past the last data chunk: the block map and trailer
                self.tail += mv
                self.pos += len(mv)
                return
            c = L.chunks[self.seq[self.si]]
            off, ln = c[3], c[4]
            if self.pos < off:   # bytes between chunks (none in 23F77; tolerated, checked via the end map)
                n = min(len(mv), off - self.pos)
                mv = mv[n:]
                self.pos += n
                continue
            if self.pos != off + self.cur_len:
                raise LayoutMismatch('DMG offset %d is not where chunk %d continues' % (self.pos, self.seq[self.si]))
            n = min(len(mv), ln - self.cur_len)
            self.cur.append(mv[:n])
            self.cur_len += n
            self.pos += n
            mv = mv[n:]
            if self.cur_len == ln:
                data = b''.join(self.cur) if len(self.cur) > 1 else bytes(self.cur[0])
                self.cur, self.cur_len = [], 0
                self._put(self.seq[self.si], data)
                self.si += 1

    def _put(self, ci, data):
        c = self.L.chunks[ci]
        fut = None
        if data is not None or self.wanted[ci]:
            fut = self.pool.submit(self._decode, ci, data)
        while True:
            if self.error:
                raise self.error
            try:
                self.ready.put((ci, fut), timeout=0.5)
                return
            except queue.Full:
                continue

    def _decode(self, ci, data):
        t, sec, ns, off, ln, crc = self.L.chunks[ci]
        if data is not None and zlib.crc32(data) != crc:
            raise LayoutMismatch('UDIF chunk %d (DMG offset %d) differs from the layout' % (ci, off))
        if not self.wanted[ci]:
            return None
        if t in UDIF_ZERO:
            return bytes(ns * SECTOR)
        if t == UDIF_LZFSE and self.lzfse is None:
            raise LayoutError('no LZFSE decoder')
        return Codecs(self.lzfse).decode(t, data, ns * SECTOR)

    # ---- dispatch (one thread, sector order)
    def _fail(self, e):
        if self.error is None:
            self.error = e if isinstance(e, LayoutError) else LayoutMismatch('stream install failed: %r' % (e,))

    def _dispatch(self):
        try:
            self.man = self.manifest_fn()
            self._prepare()
            active = []
            k = 0
            ents = self.ents
            while True:
                item = self.ready.get()
                if item is None:
                    break
                ci, fut = item
                if fut is None:
                    continue
                out = fut.result()
                if out is None:
                    continue
                t, sec, ns = self.L.chunks[ci][:3]
                cs, ce = sec * SECTOR, (sec + ns) * SECTOR
                while k < len(ents) and ents[k][0] < ce:
                    active.append(ents[k])
                    k += 1
                keep = []
                mv = memoryview(out)
                for e in active:
                    s, n, o, lo = e
                    a, b = max(s, cs), min(s + n, ce)
                    if a < b:
                        self._piece(o, lo + (a - s), mv[a - cs:b - cs])
                    if s + n > ce:
                        keep.append(e)
                active = keep
            for fd in self.big.values():   # only after an abort: big files still open
                os.close(fd)
            self.big.clear()
            while self.copies:
                _, oo, i, k = heapq.heappop(self.copies)
                self.wq.put(('c', oo, i, 0, k))
            for _ in self.wthreads:
                self.wq.put(None)
        except BaseException as e:   # noqa: BLE001 - surfaced through feed/finish
            self._fail(e)
            for fd in self.big.values():
                os.close(fd)
            self.big.clear()
            for _ in self.wthreads:
                self.wq.put(None)

    def _prepare(self):
        """Sizes, paths and pins per object, from the manifest (rel -> (kind, size, sha256, target, exec, mtime))."""
        man = self.man
        self.rels = list(man)
        tools = self.L.header['tools']
        pins = self.L.header.get('tool_pins', {})
        self.opaths, self.opins = [], []
        for o, (idxs, exts) in enumerate(self.L.objects):
            paths, pin = [], None
            for i in idxs:
                if i < len(self.rels):
                    rel = self.rels[i]
                    m = man[rel]
                    if m[0] != 'f':
                        raise LayoutMismatch('layout file %d is a %r in the manifest' % (i, m[0]))
                    paths.append((rel, os.path.join(self.root, rel), 0o555 if m[4] else 0o444, m[5]))
                    p = (m[1], m[2])
                else:
                    n = tools[i - len(self.rels)]
                    paths.append((None, os.path.join(self.tools_dir, n), 0o444, None))
                    p = (pins[n]['size'], pins[n]['sha256'])
                if pin is not None and pin != p:
                    raise LayoutMismatch('hard-linked layout files pin different contents')
                pin = p
            self.opaths.append(paths)
            self.opins.append(pin)
            self.left[o] = pin[0]
            if sum(nb for _, nb in exts) * self.L.bs < pin[0] or (exts and (sum(nb for _, nb in exts) - 1) * self.L.bs >= pin[0]):
                raise LayoutMismatch('layout extents of %s do not fit its pinned size' % paths[0][1])
            self.osha[o] = hashlib.sha256()
        self.ocount = sum(1 for p in self.opins if p[0])
        self.last_progress = 0.0

    def _piece(self, o, lo, mv):
        """Dispatcher: one decoded byte range of object o at logical offset lo."""
        if o < 0:
            self.link_text[~o] = bytes(mv)
            return
        size = self.opins[o][0]
        if lo >= size:
            return
        mv = mv[:size - lo]
        if lo == self.ocur[o] and self.oorder[o]:
            self.osha[o].update(mv)
            self.ocur[o] += len(mv)
        else:
            self.oorder[o] = False
        if lo == 0:
            self.ohead[o] = bytes(mv[:4096])
        self.left[o] -= len(mv)
        if size > BIG:   # big files stream to disk from here, in pieces (never whole in memory), as frostline_extract
            fd = self.big.get(o)
            if fd is None:
                fd = self.big[o] = self._open(self.opaths[o][0][1], 0o600)
            view, at = mv, lo
            while len(view):
                n = os.pwrite(fd, view, at)
                view, at = view[n:], at + n
            with self.wlock:
                self.written += len(mv)
            if not self.left[o]:
                self._complete_big(o, self.big.pop(o))
            return
        parts = self.oparts[o]
        if parts is None:
            parts = self.oparts[o] = []
        parts.append((lo, mv))
        if self.left[o]:
            return
        self.oparts[o] = None
        if len(parts) > 1:
            parts.sort(key=lambda x: x[0])
        pieces = [p for _, p in parts]
        self._check(o, pieces)
        kind = _macho_kind(self.ohead[o] or b'')
        self.ohead[o] = None
        units = min(256, max(1, size >> 20))
        for _ in range(units):
            self.inflight.acquire()
        self.wq.put(('w', o, pieces, units, kind))
        self._defer_copies(o, kind)

    def _defer_copies(self, o, kind):
        """Dispatcher: the other names of a hard-linked file are written when the stream reaches their place in manifest
        order (where 7-Zip writes them), copied from the first name: writing them next to the first name scatters
        directory and inode updates over the tree (MEASURED 23F77: ~20 % fewer bytes per write IO)."""
        idxs = self.L.objects[o][0]
        for i in range(1, len(self.opaths[o])):
            heapq.heappush(self.copies, (idxs[i], o, i, kind))
        if idxs[0] > self.frontier:
            self.frontier = idxs[0]
        while self.copies and self.copies[0][0] <= self.frontier:
            _, oo, i, k = heapq.heappop(self.copies)
            self.wq.put(('c', oo, i, 0, k))

    def _check(self, o, pieces):
        size, want = self.opins[o]
        if self.oorder[o] and self.ocur[o] == size:
            got = self.osha[o].hexdigest()
        else:
            h = hashlib.sha256()
            for p in pieces:
                h.update(p)
            got = h.hexdigest()
        self.osha[o] = None
        if got != want:
            raise LayoutMismatch('%s does not match the pinned manifest (sha256)' % (self.opaths[o][0][0] or self.opaths[o][0][1]))

    # ---- writers (small files whole, like frostline_extract's writer pool)
    def _writer(self):
        q = self.wq
        while True:
            job = q.get()
            if job is None:
                return
            op, o, arg, units, kind = job
            try:
                if self.error is None:
                    size = self.opins[o][0]
                    if op == 'w':
                        rel, path, mode, mtime = self.opaths[o][0]
                        fd = self._open(path, mode)
                        try:
                            for p in arg:
                                view = p
                                while len(view):
                                    n = os.write(fd, view)
                                    view = view[n:]
                            self._finalize(fd, rel, path, mode, mtime, size)
                        finally:
                            os.close(fd)
                        with self.pcv:
                            self.pdone.add(o)
                            self.pcv.notify_all()
                        self._done(o, kind, size, 1, primary=True)
                    else:
                        self._copy(o, arg, kind)
            except BaseException as e:   # noqa: BLE001
                self._fail(e)
                with self.pcv:
                    self.pcv.notify_all()
            finally:
                for _ in range(units):
                    self.inflight.release()

    def _finalize(self, fd, rel, path, mode, mtime, size):
        if mtime is not None:
            os.utime(fd, ns=(mtime, mtime))
        st = os.fstat(fd)
        if stat.S_IMODE(st.st_mode) != mode:
            os.fchmod(fd, mode)
            st = os.fstat(fd)
        if st.st_size != size:
            raise LayoutMismatch('%s has %d bytes, pinned %d' % (path, st.st_size, size))
        if rel is not None:
            self.stats[rel] = (st.st_mode, st.st_size, st.st_mtime_ns, st.st_ino)

    def _copy(self, o, i, kind):
        """Writer: name i of object o, copied from its first name once that is complete."""
        with self.pcv:
            while o not in self.pdone and self.error is None:
                self.pcv.wait(1.0)
        if self.error is not None:
            return
        size = self.opins[o][0]
        rel, path, mode, mtime = self.opaths[o][i]
        src = os.open(self.opaths[o][0][1], os.O_RDONLY | os.O_CLOEXEC)
        try:
            fd = self._open(path, mode)
            try:
                done = 0
                while done < size:
                    n = os.copy_file_range(src, fd, size - done, done, done)
                    if n <= 0:
                        raise OSError('copy_file_range stopped at %d of %d' % (done, size))
                    done += n
                self._finalize(fd, rel, path, mode, mtime, size)
            finally:
                os.close(fd)
        finally:
            os.close(src)
        self._done(o, kind, size, 1)

    def _done(self, o, kind, nbytes, names, primary=False):
        with self.wlock:
            self.written += nbytes
            self.census[kind] += names
            if primary:
                self.ocount -= 1
            if self.progress and time.monotonic() - self.last_progress > 0.25:
                self.last_progress = time.monotonic()
                self.progress(self.written)

    def _open(self, path, mode):
        flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
        try:
            return os.open(path, flags, mode)
        except FileNotFoundError:
            os.makedirs(os.path.dirname(path), 0o755, exist_ok=True)
            return os.open(path, flags, mode)

    def _complete_big(self, o, fd):
        """Dispatcher: a big file is complete on disk (its first name); other names are copied in manifest order."""
        size = self.opins[o][0]
        fds = [fd]
        try:
            if self.oorder[o] and self.ocur[o] == size:
                self._check(o, [])
            else:   # out of logical order: hash the written file (page cache)
                h = hashlib.sha256()
                with open(self.opaths[o][0][1], 'rb') as f:
                    for b in iter(lambda: f.read(8 << 20), b''):
                        h.update(b)
                self.oorder[o], self.ocur[o] = True, size
                self.osha[o] = h
                self._check(o, [])
            kind = _macho_kind(self.ohead[o] or b'')
            self.ohead[o] = None
            rel, path, mode, mtime = self.opaths[o][0]
            os.fchmod(fd, mode)
            self._finalize(fd, rel, path, mode, mtime, size)
            with self.pcv:
                self.pdone.add(o)
                self.pcv.notify_all()
            self._done(o, kind, 0, 1, primary=True)
            self._defer_copies(o, kind)
        finally:
            for x in fds:
                os.close(x)

    # ---- end
    def abort(self):
        if self.error is None:
            self.error = LayoutError('aborted')
        try:
            while True:
                self.ready.get_nowait()
        except queue.Empty:
            pass
        try:
            self.ready.put_nowait(None)
        except queue.Full:
            pass
        self.dispatcher.join(timeout=30)
        if self.own_pool:
            self.pool.shutdown(wait=False, cancel_futures=True)

    def finish(self, dmg_sha256=None):
        """After the last DMG byte: the end map, the rest of the tree, the report."""
        try:
            return self._finish(dmg_sha256)
        finally:
            if self.own_pool:
                self.pool.shutdown(wait=False, cancel_futures=True)

    def _finish(self, dmg_sha256):
        L, h = self.L, self.L.header
        if dmg_sha256 is not None and dmg_sha256 != h['dmg_sha256']:
            raise LayoutMismatch('the DMG\'s sha256 differs from the layout\'s')
        while self.si < len(self.seq) and L.chunks[self.seq[self.si]][0] in UDIF_ZERO:
            self._put(self.seq[self.si], None)
            self.si += 1
        if self.si != len(self.seq) or self.cur_len:
            raise LayoutMismatch('the DMG ended before the layout\'s last chunk')
        while True:
            try:
                self.ready.put(None, timeout=0.5)
                break
            except queue.Full:
                if self.error:
                    raise self.error
        self.dispatcher.join()
        for t in self.wthreads:
            t.join()
        if self.error:
            raise self.error
        # the DMG's own block map (it arrives last) must be the one the layout was made from
        tail = bytes(self.tail)
        koff = h['koly']['xml_offset'] - h['data_end']
        if len(tail) < 512 or parse_koly(tail[-512:]) != h['koly'] or \
                hashlib.sha256(tail[koff:koff + h['koly']['xml_length']]).hexdigest() != h['plist_sha256']:
            raise LayoutMismatch('the DMG\'s block map differs from the layout')
        got = sorted(chunk_key(c) for _, cs in parse_blkx(tail[koff:koff + h['koly']['xml_length']],
                                                       h['koly']['data_fork_offset']) for c in cs)
        if got != sorted(chunk_key(c) for c in L.chunks):
            raise LayoutMismatch('the DMG\'s chunk table differs from the layout')
        if self.ocount:
            raise LayoutMismatch('%d layout files incomplete at the end of the DMG' % self.ocount)
        return self._complete_tree()

    def _complete_tree(self):
        man = self.man
        root = self.root
        made_files = set()
        for o, paths in enumerate(self.opaths):
            if not self.opins[o][0]:
                continue
            for rel, *_ in paths:
                if rel is not None:
                    made_files.add(rel)
        link_rels = {}
        for k, (idx, off, ln) in enumerate(self.L.links):
            link_rels[self.rels[idx]] = k
        problems = self.problems
        dirs = [rel for rel, m in man.items() if m[0] == 'd']
        for rel in sorted(dirs, key=lambda p: p.count('/')):
            p = os.path.join(root, rel)
            try:
                os.mkdir(p, 0o755)
            except FileExistsError:
                if not stat.S_ISDIR(os.lstat(p).st_mode):
                    raise LayoutMismatch('%s is not a directory' % rel)
        n_empty = 0
        for rel, m in man.items():
            if m[0] == 'f' and rel not in made_files:
                if m[1] != 0:
                    problems['missing'].append(rel)
                    continue
                if m[2] != hashlib.sha256(b'').hexdigest():
                    problems['sha256'].append(rel)
                    continue
                fd = os.open(os.path.join(root, rel), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                             0o555 if m[4] else 0o444)
                try:
                    os.fchmod(fd, 0o555 if m[4] else 0o444)
                    os.utime(fd, ns=(m[5], m[5]))
                    st = os.fstat(fd)
                    self.stats[rel] = (st.st_mode, st.st_size, st.st_mtime_ns, st.st_ino)
                finally:
                    os.close(fd)
                self.census['not_macho'] += 1
                n_empty += 1
            elif m[0] == 'l':
                k = link_rels.get(rel)
                text = self.link_text.get(k) if k is not None else None
                if text is None:
                    problems['missing'].append(rel)
                    continue
                if text.rstrip(b'\0').decode('utf-8', 'surrogateescape') != m[3]:
                    problems['link'].append(rel)
                    continue
                p = os.path.join(root, rel)
                os.symlink(m[3], p)
                os.utime(p, ns=(m[5], m[5]), follow_symlinks=False)
                st = os.lstat(p)
                self.stats[rel] = (st.st_mode, st.st_size, st.st_mtime_ns, st.st_ino)
        if any(problems.values()):
            raise LayoutMismatch('tree differs from the manifest: %s' % json.dumps({k: v[:3] for k, v in problems.items() if v}))
        for rel in sorted(dirs, key=lambda p: -p.count('/')):
            p = os.path.join(root, rel)
            os.utime(p, ns=(man[rel][5], man[rel][5]))
            os.chmod(p, 0o555)
            st = os.lstat(p)
            self.stats[rel] = (st.st_mode, st.st_size, st.st_mtime_ns, st.st_ino)
        if len(self.stats) != len(man):
            raise LayoutMismatch('%d entries made, the manifest has %d' % (len(self.stats), len(man)))
        files = sum(1 for m in man.values() if m[0] == 'f')
        census = self.census
        report = {
            'seconds': round(time.monotonic() - self.t0, 2), 'pipeline': 'stream-apfs', 'entries': len(self.stats),
            'listed': len(self.stats), 'created_empty_dirs': 0, 'bytes': self.written, 'manifest_entries': len(man),
            'missing': 0, 'missing_sample': [], 'extra': 0, 'extra_sample': [], 'type_mismatch': 0, 'size_mismatch': 0,
            'sha256_mismatch': 0, 'symlink_target_mismatch': 0, 'mismatch_sample': [], 'files_sha256_checked': files,
            'empty_files': n_empty, 'mach_o_census': census, 'layout_objects': len(self.L.objects),
            'verified': 'in flight: every file against the pinned manifest as it completed (stream-apfs)',
            'stats': self.stats,
        }
        report['ok'] = census['thin_other'] == 0 and census['fat_without_arm64'] == 0
        return report


def chunk_key(c):
    """(sector, sectors, codec, DMG offset, length); zero chunks carry no DMG bytes, so no offset."""
    if c[0] in UDIF_ZERO:
        return (c[1], c[2], c[0], 0, 0)
    return (c[1], c[2], c[0], c[3], c[4])


# ------------------------------------------------------------------------------------------------------ CLI

def _setup_mod():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import frostline_setup as S
    return S


def _lzfse(S):
    import frostline_stream as FS
    lz = FS.lzfse_library(S.cache_root(None) / 'tools', log=print)
    if lz is None:
        raise SystemExit('no LZFSE decoder')
    return lz


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    m = sub.add_parser('make-layout', help='write the layout of a runtime DMG')
    m.add_argument('dmg')
    m.add_argument('out')
    m.add_argument('--key', help='setup key (default: the default runtime descriptor)')
    c = sub.add_parser('check-layout', help='install a tree from a DMG file through the stream sink (as setup would)')
    c.add_argument('dmg')
    c.add_argument('layout')
    c.add_argument('dest')
    c.add_argument('--key', help='setup key (default: the default runtime descriptor)')
    c.add_argument('--jobs', type=int, default=4)
    c.add_argument('--writers', type=int, default=4)
    a = ap.parse_args(argv)
    S = _setup_mod()
    a.key = a.key or S.DEFAULT_KEY
    row = S.BUILDS[a.key]
    lz = _lzfse(S)
    if a.cmd == 'make-layout':
        blob, header = make_layout(a.dmg, S.SETUP_DATA / row['manifest'], row, S.RUNTIME_TOOLS, lz)
        with open(a.out + '.tmp', 'wb') as f:
            f.write(blob)
        os.replace(a.out + '.tmp', a.out)
        print(json.dumps(dict(header, layout_bytes=len(blob), layout_sha256=hashlib.sha256(blob).hexdigest()), indent=1, sort_keys=True))
        return 0
    L = Layout(open(a.layout, 'rb').read())
    L.check_row(row)
    os.makedirs(a.dest)
    root = os.path.join(a.dest, 'RuntimeRoot')
    os.mkdir(root, 0o755)
    box = {}
    t = threading.Thread(target=lambda: box.update(m=S.load_manifest_mtimes(row)))
    t.start()

    def man():
        t.join()
        return box['m']
    t0 = time.monotonic()
    sink = ApfsSink(L, root, os.path.join(a.dest, 'tools'), man, lzfse=lz, jobs=a.jobs, writers=a.writers)
    with open(a.dmg, 'rb') as f:
        while True:
            b = f.read(8 << 20)
            if not b:
                break
            sink.feed(b)
    rep = sink.finish()
    rep.pop('stats')
    rep['wall_seconds'] = round(time.monotonic() - t0, 1)
    print(json.dumps(rep, indent=1, sort_keys=True))
    return 0 if rep['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
