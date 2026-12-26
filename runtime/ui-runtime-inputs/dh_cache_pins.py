#!/usr/bin/env python3
"""lab 2 t176 + fix-1215: may DisplayHost map the admitted simulator shared cache? The runner's self-check before DisplayHost starts.

DisplayHost patches QuartzCore and libsystem_platform at offsets measured on the ON-DISK images (__TEXT at 0), compares method
code windows of six more images with their on-disk files, and places branch islands within branch range of the patched code.
With a cached image those offsets stay valid only when the cache builder kept the image's layout, the pinned bytes are the
same, the compared windows differ only by proven builder rewrites, and there is room for the islands that belongs to no one
(runtime/arm-genuine-ca/dh_image.h). This module proves exactly that on the admitted cache files before the runner gives
DisplayHost the cache:

  0. what DisplayHost needs comes from the BUILD, not the table: every DH_CACHE_* declaration in the kit's sealed DisplayHost
     sources (dh_image.h; each is a compile-time check against the constant its code uses). The table for this runtime
     (dh_cache_pins/<ProductBuildVersion>.json, schema 2, its "runtime" = the view's build) must list exactly that set:
     every text pin, pointer pin, pointer scan, island (sites and sizes) and code window; a missing or an extra row refuses;
  1. every image the table names (patched, compared, island host) has its on-disk SHA-256 and LC_UUID pinned and matching;
  2. for every such image: it is in the cache once, with the on-disk LC_UUID, __TEXT at the header, and every on-disk
     section at the same offset and size inside the same-named cache segment (the rule dh_img_open checks in process);
  3. every pinned byte range ("text") is the same bytes on disk, in the table and at its translated cache address;
  4. every pinned pointer ("pointer": the blend-kernel table) and scan ("pointer-scan": vtable slots) decodes from the cache's
     slide info to the cache address of its on-disk target, and NULL stays NULL;
  5. every code window differs from disk only by the cache builder's ADRP / LDR / ADD pair rewrites, by exact encoding, each
     proven by its target (rewrite_window, the same rule as dh_image.h dh_rewrite_window);
  6. every island group fits in ONE reservation: the zero bytes on a host image's last __TEXT page after its __TEXT, inside an
     R-X cache mapping, after the cache header tables, overlapping no segment of any cache image, within branch reach of every
     site. The reservations go to DisplayHost (LINUX_DISPLAYHOST_ISLANDS), which places islands only there.

check() never raises for a refusal: it returns {'ok': False, 'reason': ...} and the runner keeps DisplayHost uncached.

  dh_cache_pins.py check CACHE_DIR VIEW_ROOT SOURCE_ROOT   (prints the verdict JSON; exit 0 PASS, 1 refused)
  dh_cache_pins.py survey CACHE_DIR VIEW_ROOT              (the layout rule over every cache image with an on-disk file)
  dh_cache_pins.py required SOURCE_ROOT                    (the set the DisplayHost sources declare)
"""
import hashlib
import json
import mmap
import os
import plistlib
import re
import struct
import sys
import time
from pathlib import Path

TABLES = Path(__file__).resolve().parent / 'dh_cache_pins'
SCHEMA = 'frostline-displayhost-cache-pins/2'
KIT_BUILT = frozenset('/usr/lib/system/libsystem_%s.dylib' % n for n in ('platform', 'pthread', 'kernel'))   # layer 3 12-12: the core's own builds
CACHE_BASE = 'dyld_sim_shared_cache_arm64'
REACH = 120 << 20       # dh_image.h DH_ISLAND_REACH
MH_DYLIB_IN_CACHE = 0x80000000
PAIR_TAIL = 16          # dh_image.h DH_PAIR_TAIL
# the DisplayHost build's sources (runtime/, as sealed in the kit): every file DisplayHost compiles that pins an image
DISPLAYHOST_SOURCES = ('arm-display', 'arm-genuine-ca', 'arm-frontboard-provider', 'arm-hid-delivery', 'arm-keyboard-service',
                       'arm-uis-initialization')
VERSION_PLIST = 'System/Library/CoreServices/SystemVersion.plist'


class Refuse(Exception):
    pass


def macho(buf, base=0):
    """(flags, uuid, [(seg, rel_vmaddr, vmsize, fileoff, filesize)], {(seg, sect): (rel_in_seg, size)}) of a thin arm64 image"""
    if len(buf) < base + 32:
        raise Refuse('header truncated')
    magic, cpu, _sub, _ft, ncmds, sizeofcmds, flags = struct.unpack_from('<IiiIIII', buf, base)
    if magic != 0xfeedfacf or cpu != 0x0100000c:
        raise Refuse('not a thin arm64 Mach-O')
    off, end = base + 32, base + 32 + sizeofcmds
    if end > len(buf):
        raise Refuse('load commands truncated')
    uuid, segs, sects, text = None, [], {}, None
    raw = []
    for _ in range(ncmds):
        cmd, size = struct.unpack_from('<II', buf, off)
        if size < 8 or off + size > end:
            raise Refuse('malformed load command')
        if cmd == 0x1b:
            uuid = bytes(buf[off + 8:off + 24])
        elif cmd == 0x19:
            name = bytes(buf[off + 8:off + 24]).rstrip(b'\0').decode()
            vmaddr, vmsize, fileoff, filesize = struct.unpack_from('<QQQQ', buf, off + 24)
            nsects = struct.unpack_from('<I', buf, off + 64)[0]
            ss = []
            for k in range(nsects):
                so = off + 72 + 80 * k
                sn = bytes(buf[so:so + 16]).rstrip(b'\0').decode()
                a, sz = struct.unpack_from('<QQ', buf, so + 32)
                ss.append((sn, a, sz))
            raw.append((name, vmaddr, vmsize, fileoff, filesize, ss))
            if name == '__TEXT':
                text = vmaddr
        off += size
    if text is None or uuid is None:
        raise Refuse('no __TEXT or no LC_UUID')
    for name, vmaddr, vmsize, fileoff, filesize, ss in raw:
        if name == '__PAGEZERO':
            continue
        segs.append((name, vmaddr - text, vmsize, fileoff, filesize))
        for sn, a, sz in ss:
            sects[(name, sn)] = (a - vmaddr, sz)
    return flags, uuid, segs, sects


class Cache:
    """the admitted cache files, mapped read-only; vmaddr -> bytes, image table, slide-info pointer decoding"""

    def __init__(self, cache_dir):
        self.maps, self.views, self.slide, self.prots = [], {}, [], []
        names = sorted(n for n in os.listdir(cache_dir)
                       if n == CACHE_BASE or (n.startswith(CACHE_BASE + '.') and n[len(CACHE_BASE) + 1:].isdigit()))
        if CACHE_BASE not in names:
            raise Refuse('no %s in the admitted directory' % CACHE_BASE)
        for n in names:
            with open(os.path.join(cache_dir, n), 'rb') as f:
                m = mmap.mmap(f.fileno(), 0, prot=mmap.PROT_READ)
            self.views[n] = m
            if m[:16] != b'dyld_v1   arm64\0':
                raise Refuse('%s is not an arm64 dyld cache' % n)
            moff, mcount = struct.unpack_from('<II', m, 16)
            for k in range(mcount):
                addr, size, fileoff, maxp, initp = struct.unpack_from('<QQQII', m, moff + 32 * k)
                self.maps.append((addr, size, fileoff, initp, n))
                self.prots.append((addr, size, maxp, initp))
            soff, scount = struct.unpack_from('<II', m, 0x138)
            for k in range(scount if soff else 0):
                addr, size, fileoff, sioff, sisize, _flags, _maxp, _initp = struct.unpack_from('<QQQQQQII', m, soff + 56 * k)
                if sisize:
                    self.slide.append((addr, size, n, sioff))
        self.main = self.views[CACHE_BASE]

    def at(self, addr, n):
        for a, size, fileoff, _ip, f in self.maps:
            if a <= addr and addr + n <= a + size:
                o = fileoff + addr - a
                return bytes(self.views[f][o:o + n])
        raise Refuse('0x%x+%d is in no cache mapping' % (addr, n))

    def view(self, addr):
        for a, size, fileoff, ip, f in self.maps:
            if a <= addr < a + size:
                return self.views[f], fileoff + addr - a, ip
        raise Refuse('0x%x is in no cache mapping' % addr)

    def images(self):
        ioff, icount = struct.unpack_from('<II', self.main, 0x1c0)
        for k in range(icount):
            addr, _mt, _ino, poff = struct.unpack_from('<QQQI', self.main, ioff + 32 * k)
            end = self.main.find(b'\0', poff, poff + 4096)
            yield addr, bytes(self.main[poff:end]).decode(errors='replace')

    def image(self, install):
        hits = [a for a, p in self.images() if p == install]
        if len(hits) != 1:
            raise Refuse('%s is in the cache %d times' % (install, len(hits)))
        return hits[0]

    def pointer(self, addr):
        """the runtime value of the pointer stored at addr (slide 0), decoded from the slide info that covers it"""
        raw = struct.unpack('<Q', self.at(addr, 8))[0]
        for a, size, f, sioff in self.slide:
            if a <= addr < a + size:
                version = struct.unpack_from('<I', self.views[f], sioff)[0]
                if raw == 0:
                    return 0
                if version == 5:   # dyld_cache_slide_info5 value_add at +16; pointer5: runtimeOffset:34 high8:8 ... auth:1
                    if raw >> 63:
                        raise Refuse('authenticated pointer at 0x%x' % addr)
                    value_add = struct.unpack_from('<Q', self.views[f], sioff + 16)[0]
                    return (value_add + (raw & ((1 << 34) - 1))) | (((raw >> 34) & 0xff) << 56)
                if version == 2:
                    delta_mask, value_mask_add = struct.unpack_from('<QQ', self.views[f], sioff + 24)
                    value = raw & ~delta_mask
                    return value + value_mask_add if value else 0
                raise Refuse('slide info version %d is not handled' % version)
        return raw   # not in a slid mapping: stored as is


# ---- 0. the set the DisplayHost build needs (dh_image.h DH_CACHE_*) ----

DECL = re.compile(r'^\s*DH_CACHE_(TEXT|POINTERS|SCAN|ISLAND|CODE)\((.*)\);(?:\s*/\*.*\*/)?\s*$')
USES = {'dh_code_same(': 'CODE', 'dh_island(': 'ISLAND', 'dh_img_addr(': 'POINTERS|SCAN'}


def _args(text):
    """split a declaration's arguments at top-level commas (string literals kept whole)"""
    out, cur, quoted, depth = [], '', False, 0
    for ch in text:
        if ch == '"':
            quoted = not quoted
        if not quoted and ch == '(':
            depth += 1
        if not quoted and ch == ')':
            depth -= 1
        if ch == ',' and not quoted and depth == 0:
            out.append(cur.strip())
            cur = ''
        else:
            cur += ch
    out.append(cur.strip())
    return out


def _lit(arg, what):
    if re.fullmatch(r'"[^"\\]*"', arg):
        return arg[1:-1]
    raise Refuse('DH_CACHE declaration: %s %r is not a string literal' % (what, arg))


def _num(arg, what):
    if re.fullmatch(r'0x[0-9a-fA-F]+|[0-9]+', arg):
        return int(arg, 0)
    raise Refuse('DH_CACHE declaration: %s %r is not a literal number' % (what, arg))


def required(src_root):
    """{'text': {(install, off, len): id}, 'pointer': {(install, off, slots): id}, 'scan': {(install, off, end, target, min): id},
    'island': {install: (sites frozenset, sizes tuple)}, 'code': {(install, off, len): id}} from the sources; Refuse if absent or
    malformed, or a source uses a cached-image helper without declaring what it needs"""
    root = Path(src_root)
    req = {'text': {}, 'pointer': {}, 'scan': {}, 'island': {}, 'code': {}, 'files': 0}
    islands = {}
    for d in DISPLAYHOST_SOURCES:
        if not (root / d).is_dir():
            raise Refuse('DisplayHost source %s missing under %s' % (d, root))
    for d in DISPLAYHOST_SOURCES:
        for path in sorted((root / d).rglob('*')):
            if path.suffix not in ('.c', '.m', '.h') or path.name == 'dh_image.h':
                continue
            text = path.read_text(errors='replace')
            kinds = set()
            for line in text.splitlines():
                if 'DH_CACHE_' not in line or line.lstrip().startswith(('#', '/*', '*', '//')):
                    continue
                m = DECL.match(line)
                if not m:
                    raise Refuse('%s: malformed DH_CACHE line %r' % (path.name, line.strip()[:80]))
                kind, a = m.group(1), _args(m.group(2))
                kinds.add(kind)
                ident, install = _lit(a[0], 'id'), _lit(a[1], 'install')
                if kind in ('TEXT', 'CODE'):
                    if len(a) != 5:
                        raise Refuse('%s: %s needs 5 arguments' % (path.name, ident))
                    key = (install, _num(a[3], 'offset'), _num(a[4], 'length'))
                    req['text' if kind == 'TEXT' else 'code'].setdefault(key, ident)
                elif kind == 'POINTERS':
                    if len(a) != 5:
                        raise Refuse('%s: %s needs 5 arguments' % (path.name, ident))
                    slots = []
                    for item in _lit(a[4], 'slots').split(','):
                        k, _, v = item.partition('=')
                        slots.append((_num(k.strip(), 'slot'), _num(v.strip(), 'target')))
                    req['pointer'][(install, _num(a[3], 'offset'), frozenset(slots))] = ident
                elif kind == 'SCAN':
                    if len(a) != 7:
                        raise Refuse('%s: %s needs 7 arguments' % (path.name, ident))
                    req['scan'][(install,) + tuple(_num(x, 'scan') for x in a[3:7])] = ident
                else:   # ISLAND
                    if len(a) < 5:
                        raise Refuse('%s: %s needs a size and a site' % (path.name, ident))
                    sites, sizes = islands.setdefault(install, (set(), []))
                    sites.update(_num(x, 'site') for x in a[4:])
                    sizes.append(_num(a[3], 'size'))
            for use, kind in USES.items():   # a cached-image helper without its declaration is an unlisted pin
                if use in text and not kinds & set(kind.split('|')):
                    raise Refuse('%s calls %s but declares no DH_CACHE_%s' % (path.name, use[:-1], kind))
            req['files'] += 1
    req['island'] = {k: (frozenset(v[0]), tuple(sorted(v[1]))) for k, v in islands.items()}
    if not (req['text'] and req['code'] and req['island']):
        raise Refuse('no DH_CACHE declarations in the DisplayHost sources under %s' % root)
    return req


def table_set(table):
    """the same shape as required(), from a schema-2 table"""
    img = table['images']
    def inst(key):
        if key not in img:
            raise Refuse('table row names image %s, which the table does not identify' % key)
        return img[key]['install']
    got = {'text': {}, 'pointer': {}, 'scan': {}, 'island': {}, 'code': {}}
    for s in table['sites']:
        install, off = inst(s['image']), int(s['offset'], 16)
        if s['kind'] == 'text':
            got['text'][(install, off, len(bytes.fromhex(s['bytes'].replace(' ', ''))))] = s['id']
        elif s['kind'] == 'pointer':
            got['pointer'][(install, off, frozenset((int(x['index']), 0 if x['target'] is None else int(x['target'], 16))
                                                    for x in s['slots']))] = s['id']
        elif s['kind'] == 'pointer-scan':
            got['scan'][(install, off, int(s['end'], 16), int(s['target'], 16), int(s.get('min', 1)))] = s['id']
        else:
            raise Refuse('%s: unknown kind %s' % (s['id'], s['kind']))
    for c in table['code']:
        got['code'][(inst(c['image']), int(c['offset'], 16), int(c['length']))] = c['id']
    for g in table['islands']:
        install = inst(g['image'])
        if install in got['island']:
            raise Refuse('two island groups for %s' % install)
        got['island'][install] = (frozenset(int(o, 16) for o in g['sites']), tuple(sorted(int(x) for x in g['sizes'])))
    return got


def coverage(req, got):
    """Refuse unless the table lists exactly what the build needs (both directions)"""
    for kind in ('text', 'pointer', 'scan', 'code'):
        missing = [req[kind][k] for k in req[kind] if k not in got[kind]]
        extra = [got[kind][k] for k in got[kind] if k not in req[kind]]
        if missing:
            raise Refuse('pin table lacks %s pin(s) the DisplayHost build needs: %s' % (kind, ', '.join(sorted(missing))[:300]))
        if extra:
            raise Refuse('pin table has %s pin(s) the DisplayHost build does not declare: %s' % (kind, ', '.join(sorted(extra))[:300]))
    if req['island'] != got['island']:
        raise Refuse('pin table islands differ from the DisplayHost build (%s)' % ', '.join(
            sorted(k.rsplit('/', 1)[-1] for k in set(req['island']) ^ set(got['island']) or
                   [k for k in req['island'] if req['island'][k] != got['island'].get(k)])))


# ---- 5. the cache builder's rewrites of a compared window (dh_image.h dh_rewrite_window) ----

def _adrp(w):
    return w & 0x9f000000 == 0x90000000


def _ldrx(w):
    return w & 0xffc00000 == 0xf9400000


def _addx(w):
    return w & 0xffc00000 == 0x91000000


def _branch(w):
    return (w & 0x7c000000 == 0x14000000 or w & 0xfe000000 == 0xd6000000 or w & 0x7e000000 == 0x34000000 or
            w & 0xff000010 == 0x54000000 or w & 0x7e000000 == 0x36000000)


def _page(w):
    v = (((w >> 5) & 0x7ffff) << 2) | ((w >> 29) & 3)
    return (v - (1 << 21) if v >> 20 else v) << 12


def rewrite_window(d, l, n, off, pc0, translate, load):
    """d, l: on-disk and live words (n in the window, then the tail); off: the window's on-disk __TEXT offset; pc0: its live
    address; translate(disk_off, length) -> live address or None; load(live address) -> stored pointer or None.
    None when every changed word is a proven rewrite, else the reason (dh_image.h dh_rewrite_window, word for word)."""
    claimed = set()
    for i in range(n):
        a, b = d[i], l[i]
        if not _adrp(a):
            if a != b and i not in claimed:
                return 'word %d %08x -> %08x is not a proven rewrite' % (i, a, b)
            continue
        if a != b and (not _adrp(b) or a & 31 != b & 31):
            return 'word %d adrp -> %08x' % (i, b)
        r, users = a & 31, []
        for k in range(i + 1, min(len(d), i + 1 + PAIR_TAIL)):
            w = d[k]
            if (_ldrx(w) or _addx(w)) and (w >> 5) & 31 == r:
                users.append(k)
                if w & 31 == r:
                    break
                continue
            if _branch(w) or w & 31 == r:
                break
        if a == b and all(d[k] == l[k] for k in users):
            continue
        if not users:
            return 'word %d changed adrp without its pair' % i
        pd = ((off + 4 * i) & ~0xfff) + _page(a)
        pl = ((pc0 + 4 * i) & ~0xfff) + _page(b)
        for k in users:
            x, y = d[k], l[k]
            ix, iy = (x >> 10) & 0xfff, (y >> 10) & 0xfff
            if (x >> 5) & 31 != (y >> 5) & 31 or x & 31 != y & 31:
                return 'word %d pair registers changed' % k
            if _ldrx(x) and _ldrx(y):
                want, got = translate(pd + ix * 8, 8), pl + iy * 8
            elif _ldrx(x) and _addx(y):
                slot = translate(pd + ix * 8, 8)
                want, got = (None if slot is None else load(slot)), pl + iy
            elif _addx(x) and _addx(y):
                want, got = translate(pd + ix, 1), pl + iy
            else:
                return 'word %d %08x -> %08x is not a pair rewrite' % (k, x, y)
            if not want or want != got:
                return 'word %d target 0x%x, expected %s' % (k, got, hex(want) if want else 'none')
            claimed.add(k)
    return None


def window_check(cache, addr, segs, dsegs, data, off, length):
    """the code window [off, off+length) of the image at cache address addr: None or the reason"""
    if length % 4 or length > 128:
        return 'window length %d' % length
    n = length // 4
    seg = next(((rel, size, live) for rel, size, live in segs.values() if rel <= off < rel + size), None)
    if not seg or seg[2] is None:
        return 'window +0x%x is in no segment' % off
    tail = max(0, min(PAIR_TAIL, (min(seg[1], seg[2][1]) - (off - seg[0]) - length) // 4))
    m = 4 * (n + tail)
    disk = disk_at(data, dsegs, off, m)
    live = cache.at(addr + translate(segs, off, m), m)
    d, l = list(struct.unpack('<%dI' % (n + tail), disk)), list(struct.unpack('<%dI' % (n + tail), live))

    def tr(a, ln):
        try:
            return addr + translate(segs, a, ln)
        except Refuse:
            return None

    def ld(a):
        try:
            return cache.pointer(a)
        except Refuse:
            return None
    return rewrite_window(d, l, n, off, addr + off, tr, ld)


def sha_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def disk_path(view_root, cache_dir, install):
    p = Path(str(view_root) + install)
    if p.is_file():
        return p
    host = Path(cache_dir) / 'host' / Path(install).name   # the cache's host-support libraries (dyld_cache.HOST_REL)
    if host.is_file():
        return host
    raise Refuse('%s has no on-disk file' % install)


def layout(cache, install, disk_bytes):
    """the cache image's header address and its segments, after proving the section-layout rule; Refuse otherwise"""
    _fl, duuid, dsegs, dsects = macho(disk_bytes)
    addr = cache.image(install)
    m, off, _ip = cache.view(addr)
    cflags, cuuid, csegs, csects = macho(m, off)
    if not cflags & MH_DYLIB_IN_CACHE:
        raise Refuse('%s cache header lacks MH_DYLIB_IN_CACHE' % install)
    if cuuid != duuid:
        raise Refuse('%s LC_UUID differs between disk and cache' % install)
    for key, (rel, size) in dsects.items():
        if csects.get(key) != (rel, size):
            raise Refuse('%s section %s,%s moved or resized in the cache' % ((install,) + key))
    cseg = {n: (rel, size) for n, rel, size, _fo, _fs in csegs}
    if cseg.get('__TEXT', (1,))[0] != 0:
        raise Refuse('%s __TEXT is not at the header' % install)
    return addr, {n: (rel, size, cseg.get(n)) for n, rel, size, _fo, _fs in dsegs}, dsegs


def translate(segs, off, length):
    """dh_img_addr: on-disk offset -> cache-relative offset, or Refuse"""
    for _name, (rel, size, live) in segs.items():
        if rel <= off < rel + size:
            if live is None:
                raise Refuse('segment of +0x%x is not in the cache image' % off)
            d = off - rel
            if d + length > size or d + length > live[1]:
                raise Refuse('+0x%x+%d runs past its segment' % (off, length))
            return live[0] + d
    raise Refuse('+0x%x is in no segment' % off)


def disk_at(disk_bytes, dsegs, off, length):
    for _n, rel, size, fileoff, filesize in dsegs:
        if rel <= off < rel + size:
            d = off - rel
            if d + length > filesize:
                raise Refuse('+0x%x is not file-backed on disk' % off)
            return disk_bytes[fileoff + d:fileoff + d + length]
    raise Refuse('+0x%x is in no on-disk segment' % off)


# ---- 6. island reservations ----

def occupied(cache):
    """[(start, end)] of every segment of every cache image, sorted, plus the cache header tables before the first image"""
    spans, first = [], None
    for addr, install in cache.images():
        first = addr if first is None else min(first, addr)
        m, off, _ip = cache.view(addr)
        magic, _cpu, _sub, _ft, ncmds, sizeofcmds, _fl = struct.unpack_from('<IiiIIII', m, off)
        if magic != 0xfeedfacf:
            raise Refuse('cache image %s has no 64-bit header' % install)
        o, end, text, segs = off + 32, off + 32 + sizeofcmds, None, []
        for _ in range(ncmds):
            cmd, size = struct.unpack_from('<II', m, o)
            if size < 8 or o + size > end:
                raise Refuse('cache image %s has malformed load commands' % install)
            if cmd == 0x19:
                name = bytes(m[o + 8:o + 24]).rstrip(b'\0')
                vmaddr, vmsize = struct.unpack_from('<QQ', m, o + 24)
                if name == b'__TEXT':
                    text = vmaddr
                if name != b'__PAGEZERO':
                    segs.append((vmaddr, vmsize))
            o += size
        if text is None:
            raise Refuse('cache image %s has no __TEXT' % install)
        spans.extend((addr + v - text, addr + v - text + s) for v, s in segs)
    if first is None:
        raise Refuse('the cache lists no images')
    lo = min(a for a, _s, _fo, _ip, _f in cache.maps)
    spans.append((lo, first))
    return sorted(spans)


def reservation(cache, host, spans):
    """(start, limit) of the reservation after host's __TEXT: its last __TEXT page, owned by no segment, in an R-X mapping,
    all zero; Refuse otherwise"""
    addr = cache.image(host)
    m, off, _ip = cache.view(addr)
    _f, _u, csegs, _s = macho(m, off)
    tsize = next(size for n, _rel, size, _fo, _fs in csegs if n == '__TEXT')
    end = addr + tsize
    lim = (end + 0xfff) & ~0xfff
    if lim == end:
        raise Refuse('%s: no bytes after __TEXT on its last page' % host)
    prot = [(a, s, mx, ip) for a, s, mx, ip in cache.prots if a <= end and lim <= a + s]
    if len(prot) != 1:
        raise Refuse('%s: slack 0x%x-0x%x is not inside one cache mapping' % (host, end, lim))
    _a, _s, maxp, initp = prot[0]
    if initp & 5 != 5 or maxp & 5 != 5 or initp & 2:
        raise Refuse('%s: slack mapping is not R-X text (init %d, max %d)' % (host, initp, maxp))
    for s, e in spans:
        if s < lim and end < e and not (s == addr and e == end):
            raise Refuse('%s: slack 0x%x-0x%x overlaps an occupied range 0x%x-0x%x' % (host, end, lim, s, e))
    if cache.at(end, lim - end) != bytes(lim - end):
        raise Refuse('%s: slack 0x%x-0x%x is not all zero' % (host, end, lim))
    return (end + 15) & ~15, lim


def build_version(view_root):
    p = Path(str(view_root)) / VERSION_PLIST
    try:
        with open(p, 'rb') as f:
            build = plistlib.load(f).get('ProductBuildVersion')
    except (OSError, plistlib.InvalidFileException, ValueError) as error:
        raise Refuse('no runtime build version (%s): %r' % (VERSION_PLIST, error))
    if not isinstance(build, str) or not re.fullmatch(r'[0-9A-Za-z]+', build):
        raise Refuse('malformed runtime build version %r' % (build,))
    return build


def load_table(view_root, cache_dir, tables_dir=TABLES):
    """the table for this runtime build (dh_cache_pins/<build>.json, schema 2), or Refuse"""
    build = build_version(view_root)
    p = Path(tables_dir) / (build + '.json')
    if not p.is_file():
        have = ', '.join(sorted(x.name for x in Path(tables_dir).glob('*.json'))) or 'none'
        raise Refuse('no DisplayHost pin table for runtime %s (have %s)' % (build, have))
    t = json.loads(p.read_text())
    if t.get('schema') != SCHEMA:
        raise Refuse('%s: schema %r, need %s' % (p.name, t.get('schema'), SCHEMA))
    if t.get('runtime') != build:
        raise Refuse('%s: table runtime %r is not the view\'s build %s' % (p.name, t.get('runtime'), build))
    for key in ('images', 'sites', 'islands', 'code'):
        if not t.get(key):
            raise Refuse('%s: empty %s' % (p.name, key))
    for key, img in t['images'].items():   # a kit_build row (KIT_BUILT, never an Apple file) is pinned by its sites alone
        if 'kit_build' in img and not (img['kit_build'] is True and img.get('install') in KIT_BUILT and not {'sha256', 'uuid'} & set(img)):
            raise Refuse('%s: image %s is marked kit_build, which only the core\'s own %s may be, with no sha256 or uuid' % (p.name, key, ', '.join(sorted(KIT_BUILT))))
        if 'kit_build' not in img and not (isinstance(img.get('install'), str) and re.fullmatch(r'[0-9a-f]{64}', img.get('sha256', '')) and
                re.fullmatch(r'[0-9a-f]{32}', img.get('uuid', ''))):
            raise Refuse('%s: image %s needs install, sha256 and uuid' % (p.name, key))
    return p.name, t


def check(cache_dir, view_root, src_root, tables_dir=TABLES):
    """the verdict: {'ok', 'reason', 'table', 'images', 'sites', 'code', 'islands', 'reservations', 'ms'}; never raises for a
    refusal"""
    t0 = time.monotonic()
    out = {'ok': False, 'reason': None, 'table': None, 'images': {}, 'sites': 0, 'code': 0, 'islands': {}, 'reservations': []}
    try:
        req = required(src_root)
        out['declared'] = {k: len(v) for k, v in req.items() if k != 'files'}
        name, table = load_table(view_root, cache_dir, tables_dir)
        out['table'] = name
        coverage(req, table_set(table))
        cache = Cache(cache_dir)
        info, by_install = {}, {}
        for key, img in table['images'].items():
            path = disk_path(view_root, cache_dir, img['install'])
            if not img.get('kit_build') and sha_file(path) != img['sha256']:
                raise Refuse('%s: on-disk SHA-256 is not the table\'s' % img['install'])
            data = path.read_bytes()
            if not img.get('kit_build') and macho(data)[1].hex() != img['uuid']:
                raise Refuse('%s: on-disk LC_UUID is not the table\'s' % img['install'])
            addr, segs, dsegs = layout(cache, img['install'], data)
            info[key] = (addr, segs, dsegs, data)
            by_install[img['install']] = key
            out['images'][key] = {'cache_address': hex(addr), 'segments': {n: hex(v[2][0]) for n, v in segs.items() if v[2]}}
        for site in table['sites']:
            addr, segs, dsegs, data = info[site['image']]
            off = int(site['offset'], 16)
            if site['kind'] == 'text':
                want = bytes.fromhex(site['bytes'].replace(' ', ''))
                if disk_at(data, dsegs, off, len(want)) != want:
                    raise Refuse('%s: on-disk bytes at +0x%x are not the table\'s' % (site['id'], off))
                got = cache.at(addr + translate(segs, off, len(want)), len(want))
                if got != want:
                    raise Refuse('%s: cache bytes at +0x%x differ (%s)' % (site['id'], off, got.hex()))
            elif site['kind'] == 'pointer':
                for slot in site['slots']:
                    o = off + 8 * int(slot['index'])
                    value = cache.pointer(addr + translate(segs, o, 8))
                    target = slot['target']
                    want = 0 if target is None else addr + translate(segs, int(target, 16), 4)
                    if value != want:
                        raise Refuse('%s: slot %s holds 0x%x, not 0x%x' % (site['id'], slot['index'], value, want))
            else:   # pointer-scan: some slot in [offset, end) holds the target (fg_patch_all, fg_patch_slot)
                end = int(site['end'], 16)
                rel, size, live = next(v for v in segs.values() if v[0] <= off < v[0] + v[1])
                end = min(end, rel + min(size, live[1]))
                want = addr + translate(segs, int(site['target'], 16), 4)
                n = sum(1 for o in range(off, end, 8) if cache.pointer(addr + translate(segs, o, 8)) == want)
                if n < int(site.get('min', 1)):
                    raise Refuse('%s: %d slots hold the target, need %s' % (site['id'], n, site.get('min', 1)))
            out['sites'] += 1
        for c in table['code']:
            addr, segs, dsegs, data = info[c['image']]
            bad = window_check(cache, addr, segs, dsegs, data, int(c['offset'], 16), int(c['length']))
            if bad:
                raise Refuse('%s: %s +%s: %s' % (c['id'], table['images'][c['image']]['install'], c['offset'], bad))
            out['code'] += 1
        spans = occupied(cache)
        for group in table['islands']:
            addr = info[group['image']][0]
            sites = [addr + int(o, 16) for o in group['sites']]
            lo, hi, need = min(sites), max(sites), 0
            for size in group['sizes']:
                need = ((need + 15) & ~15) + int(size)
            best, why = None, []
            for host in group['hosts']:
                if host not in info:
                    raise Refuse('%s: island host %s is not an identified table image' % (group['id'], host))
                try:
                    start, limit = reservation(cache, table['images'][host]['install'], spans)
                except Refuse as error:
                    why.append(str(error))
                    continue
                if start + need <= limit and start + need <= lo + REACH and start + REACH >= hi:
                    best = (host, start, limit)
                    break
                why.append('%s: %d bytes free or out of reach' % (host, limit - start))
            if not best:
                raise Refuse('%s: no reservation of %d bytes (%s)' % (group['id'], need, '; '.join(why)[:300]))
            host, start, limit = best
            haddr = info[host][0]
            out['islands'][group['id']] = {'host': host, 'at': hex(start), 'free': limit - start, 'need': need}
            out['reservations'].append({'site': table['images'][group['image']]['install'], 'host': table['images'][host]['install'],
                                        'rel': start - haddr, 'len': limit - start})
        out['ok'] = True
    except Refuse as error:
        out['reason'] = str(error)
    except (OSError, ValueError, KeyError, StopIteration, struct.error, TypeError) as error:
        out['reason'] = 'self-check error: %r' % (error,)
    out['ms'] = round((time.monotonic() - t0) * 1000, 1)
    return out


def islands_env(verdict):
    """LINUX_DISPLAYHOST_ISLANDS for a PASS verdict (dh_image.h dh_resv_parse)"""
    return ';'.join('%s>%s@0x%x+0x%x' % (r['site'], r['host'], r['rel'], r['len']) for r in verdict['reservations'])


OWN_ISLANDS = ('/System/Library/Frameworks/QuartzCore.framework/QuartzCore', '/System/Library/Frameworks/IOSurface.framework/IOSurface')


def own_islands(cache_dir, installs=OWN_ISLANDS):
    """LINUX_DISPLAYHOST_ISLANDS for a cache that a runtime brings itself: room on each patched image's own last page, by the rule of
    reservation(). There is no file to compare such an image with: DisplayHost checks every site by its row for the image's UUID.
    An image without room is refused: a hook that finds none stays off, and nobody would know."""
    cache = Cache(cache_dir)
    spans, rows = occupied(cache), []
    for install in installs:
        start, limit = reservation(cache, install, spans)
        rows.append({'site': install, 'host': install, 'rel': start - cache.image(install), 'len': limit - start})
    return islands_env({'reservations': rows})


def survey(cache_dir, view_root):
    """the layout rule over every cache image that has an on-disk file (lab evidence, not run at launch)"""
    cache = Cache(cache_dir)
    counts = {'images': 0, 'held': 0, 'no_disk': 0, 'refused': []}
    for _addr, install in cache.images():
        counts['images'] += 1
        try:
            data = disk_path(view_root, cache_dir, install).read_bytes()
        except (Refuse, OSError):
            counts['no_disk'] += 1
            continue
        try:
            layout(cache, install, data)
            counts['held'] += 1
        except Refuse as error:
            counts['refused'].append([install, str(error)])
    return counts


if __name__ == '__main__':
    cmd = sys.argv[1] if len(sys.argv) > 1 else None
    if cmd == 'check' and len(sys.argv) == 5:
        verdict = check(sys.argv[2], sys.argv[3], sys.argv[4])
        print(json.dumps(verdict, indent=1))
        raise SystemExit(0 if verdict['ok'] else 1)
    if cmd == 'survey' and len(sys.argv) == 4:
        print(json.dumps(survey(sys.argv[2], sys.argv[3]), indent=1))
        raise SystemExit(0)
    if cmd == 'required' and len(sys.argv) == 3:
        r = required(sys.argv[2])
        print(json.dumps({k: (sorted(map(str, v)) if isinstance(v, dict) else v) for k, v in r.items()}, indent=1))
        raise SystemExit(0)
    raise SystemExit(__doc__)
