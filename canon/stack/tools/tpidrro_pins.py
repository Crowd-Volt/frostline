#!/usr/bin/env python3
"""Find the TPIDRRO_EL0 sites of an iOS simulator runtime and write them as Darling's pin table.

Apple's arm64 code reads the thread's TSD base from TPIDRRO_EL0, which Linux keeps at 0. Darling emulates
the three reads that a simulator runtime makes (tpidrro_emulation.c), and mldr binds them to authenticated
mappings (mldr tpidrro.c). Until lab 3 v127 those pins were C constants for 23F77 only. This tool makes them
data: `scan` reads one runtime and writes a JSON row, `emit-c` turns one or more rows into the header that
libsystem_kernel compiles (the GENERATED block in tpidrro_emulation.c).

  tpidrro_pins.py scan --build 24B8117 --runtime-root <.../RuntimeRoot> [--cache-dir <dir>] > 24B8117.json
  tpidrro_pins.py emit-c 23F77.json 24B8117.json > table.inc   (pasted between the GENERATED markers)

What a row pins (all MEASURED from the runtime's own files, nothing is typed by hand):
  - dyld_sim: file SHA-256, LC_UUID, Mach-O type, and the two `mrs x8, tpidrro_el0; and; ldr w8, [x8, #0x18]`
    sequences (_os_unfair_lock_assert_owner / _assert_not_owner, named from dyld_sim's own symbol table);
  - libdyld: `ldr w16, [x0, #8]; mrs x17, tpidrro_el0; and; ldr x17, [x17, x16, lsl #3]` (__tlv_get_addr).
    When libdyld is a file (26.x), its SHA-256 and UUID; when it exists only in Apple's prebuilt shared
    cache (27.x), the root path is "@cache/..." and the image is authenticated in the mapped cache by its
    LC_UUID, Mach-O type and words (mldr find_cached), not by a file hash.
Seen so far (port study 11-16, lab 3 v127): the same words in 18.6, 26.0, 26.5 and 27.2.
"""
import argparse, hashlib, json, mmap, os, struct, sys

W_ASSERT = (0xd53bd068, 0x927db108, 0xb9401908)              # mrs x8, tpidrro; and x8, x8, #~7 (48-bit); ldr w8, [x8, #0x18]
W_TLV = (0xb9400810, 0xd53bd071, 0x927df231, 0xf8707a31)     # ldr w16, [x0, #8]; mrs x17, tpidrro; and; ldr x17, [x17, x16, lsl #3]
ROLES = {  # role -> (C site name, words, base_reg, mask, imm, index_reg, index_shift, index_from_x0)
    'assert_owner': ('dyld_sim:_os_unfair_lock_assert_owner', W_ASSERT, 8, 0x0000fffffffffff8, 0x18, -1, 0, -1),
    'assert_not_owner': ('dyld_sim:_os_unfair_lock_assert_not_owner', W_ASSERT, 8, 0x0000fffffffffff8, 0x18, -1, 0, -1),
    'tlv_get_addr': ('libdyld:__tlv_get_addr', W_TLV, 17, 0xfffffffffffffff8, 0, 16, 3, 8),
}
ROLE_ID = {'assert_owner': 0, 'assert_not_owner': 1, 'tlv_get_addr': 2}   # 3 = libpthread's __chkstk_darwin (hand pin)
CACHE_BASE = 'dyld_sim_shared_cache_arm64'


def macho(buf, base=0):
    """(filetype, uuid bytes, {segname: (vmaddr, vmsize, fileoff)}, symtab (symoff, nsyms, stroff)) of a thin arm64 image"""
    magic, cpu, _sub, ftype, ncmds, _size = struct.unpack_from('<IiiIII', buf, base)
    if magic != 0xfeedfacf or cpu != 0x0100000c:
        raise SystemExit('not a thin arm64 Mach-O (universal files need thinning; mldr hashes the whole file)')
    off, uuid, segs, symtab = base + 32, None, {}, None
    for _ in range(ncmds):
        cmd, size = struct.unpack_from('<II', buf, off)
        if cmd == 0x1b:
            uuid = bytes(buf[off + 8:off + 24])
        elif cmd == 0x19:
            name = bytes(buf[off + 8:off + 24]).rstrip(b'\0').decode()
            vmaddr, vmsize, fileoff = struct.unpack_from('<QQQ', buf, off + 24)
            segs[name] = (vmaddr, vmsize, fileoff)
        elif cmd == 0x2:
            symtab = struct.unpack_from('<IIII', buf, off + 8)
        off += size
    return ftype, uuid, segs, symtab


def find_words(buf, words, start, end):
    pat = struct.pack('<%dI' % len(words), *words)
    out, i = [], buf.find(pat, start, end)
    while i >= 0:
        if (i - start) % 4 == 0:
            out.append(i - start)
        i = buf.find(pat, i + 4, end)
    return out


def symbols(buf, symtab):
    if not symtab:
        return {}
    symoff, nsyms, stroff, _strsize = symtab
    out = {}
    for k in range(nsyms):
        strx, ntype, _sect, _desc, value = struct.unpack_from('<IBBHQ', buf, symoff + 16 * k)
        if ntype & 0x0e == 0x0e and value:   # N_SECT
            end = buf.find(b'\0', stroff + strx)
            out[bytes(buf[stroff + strx:end]).decode(errors='replace')] = value
    return out


def file_image(path):
    data = open(path, 'rb').read()
    ftype, uuid, segs, symtab = macho(data)
    text = segs.get('__TEXT')
    if not text or text[0] != 0 or text[2] != 0:
        raise SystemExit('%s: __TEXT is not at vmaddr 0 / file offset 0' % path)
    return data, ftype, uuid, text[1], symbols(data, symtab), hashlib.sha256(data).hexdigest()


def cache_image(cache_dir, install):
    """(memory view of the image's __TEXT, filetype, uuid, cache uuid) for an image found only in the prebuilt cache"""
    files = sorted(n for n in os.listdir(cache_dir) if n == CACHE_BASE or (n.startswith(CACHE_BASE + '.') and n[len(CACHE_BASE) + 1:].isdigit()))
    maps, views = [], {}
    for n in files:
        f = open(os.path.join(cache_dir, n), 'rb')
        m = mmap.mmap(f.fileno(), 0, prot=mmap.PROT_READ)
        views[n] = m
        if m[:16] != b'dyld_v1   arm64\0':
            raise SystemExit('%s: not an arm64 dyld cache' % n)
        moff, mcount = struct.unpack_from('<II', m, 16)
        for k in range(mcount):
            addr, size, fileoff, _maxp, initp = struct.unpack_from('<QQQII', m, moff + 32 * k)
            maps.append((addr, size, fileoff, initp, n))
    main = views[CACHE_BASE]
    platform = struct.unpack_from('<I', main, 0xd8)[0]
    if platform != 7:
        raise SystemExit('cache platform %d is not iOS simulator (7)' % platform)
    ioff, icount = struct.unpack_from('<II', main, 0x1c0)
    want = install.encode() + b'\0'
    hits = []
    for k in range(icount):
        addr, _mt, _ino, poff = struct.unpack_from('<QQQI', main, ioff + 32 * k)
        if main[poff:poff + len(want)] == want:
            hits.append(addr)
    if len(hits) != 1:
        raise SystemExit('%s is in the cache %d times' % (install, len(hits)))
    addr = hits[0]
    for a, size, fileoff, initp, n in maps:
        if a <= addr < a + size:
            if not initp & 4:
                raise SystemExit('%s __TEXT is not in an executable cache mapping' % install)
            m, base = views[n], fileoff + (addr - a)
            ftype, uuid, segs, _sym = macho(m, base)
            vmaddr, vmsize, _fo = segs['__TEXT']
            if vmaddr != addr or addr + vmsize > a + size:
                raise SystemExit('%s __TEXT extent does not fit its cache mapping' % install)
            return m, base, vmsize, ftype, uuid, bytes(main[0x58:0x68]), n
    raise SystemExit('%s address 0x%x is in no cache mapping' % (install, addr))


def uuid_str(u):
    h = u.hex().upper()
    return '%s-%s-%s-%s-%s' % (h[:8], h[8:12], h[12:16], h[16:20], h[20:])


def scan(a):
    root = a.runtime_root
    row = {'build': a.build, 'images': [], 'sites': []}
    data, ftype, uuid, text, syms, digest = file_image(os.path.join(root, 'usr/lib/dyld_sim'))
    offs = find_words(data, W_ASSERT, 0, text)
    if len(offs) != 2:
        raise SystemExit('dyld_sim: %d assert sequences (the known shape has 2)' % len(offs))
    owner = syms.get('__os_unfair_lock_assert_owner') or syms.get('_os_unfair_lock_assert_owner')
    not_owner = syms.get('__os_unfair_lock_assert_not_owner') or syms.get('_os_unfair_lock_assert_not_owner')
    named = 'order'
    if owner is not None and not_owner is not None:
        by = lambda o, f: f is not None and f <= o < f + 0x40
        if by(offs[0], owner) and by(offs[1], not_owner):
            named = 'symbols'
        elif by(offs[1], owner) and by(offs[0], not_owner):
            offs.reverse(); named = 'symbols'
    row['images'].append({'name': 'dyld_sim@' + a.build, 'root_path': 'usr/lib/dyld_sim', 'sha256': digest,
                          'uuid': uuid_str(uuid), 'filetype': ftype})
    for role, o in zip(('assert_owner', 'assert_not_owner'), offs):
        row['sites'].append({'role': role, 'image': 0, 'first': o, 'named_by': named})
    lib = os.path.join(root, 'usr/lib/system/libdyld.dylib')
    if os.path.isfile(lib):
        data, ftype, uuid, text, _s, digest = file_image(lib)
        offs = find_words(data, W_TLV, 0, text)
        row['images'].append({'name': 'libdyld@' + a.build, 'root_path': 'usr/lib/system/libdyld.dylib', 'sha256': digest,
                              'uuid': uuid_str(uuid), 'filetype': ftype})
    else:
        if not a.cache_dir:
            raise SystemExit('libdyld.dylib is not a file in this runtime: pass --cache-dir (its prebuilt shared cache)')
        m, base, vmsize, ftype, uuid, cuuid, cfile = cache_image(a.cache_dir, '/usr/lib/system/libdyld.dylib')
        offs = find_words(m, W_TLV, base, base + vmsize)
        row['images'].append({'name': 'libdyld@' + a.build, 'root_path': '@cache/usr/lib/system/libdyld.dylib', 'sha256': '0' * 64,
                              'uuid': uuid_str(uuid), 'filetype': ftype, 'cache_uuid': uuid_str(cuuid), 'cache_file': cfile})
    if len(offs) != 1:
        raise SystemExit('libdyld: %d __tlv_get_addr sequences (the known shape has 1)' % len(offs))
    row['sites'].append({'role': 'tlv_get_addr', 'image': 1, 'first': offs[0], 'named_by': 'shape'})
    json.dump(row, sys.stdout, indent=1)
    print()


def c_bytes(h):
    return '{ ' + ', '.join('0x%s' % h[i:i + 2] for i in range(0, len(h), 2)) + ' }'


def emit_c(a):
    rows = [json.load(open(p)) for p in a.rows]
    out = ['// GENERATED by canon/stack/tools/tpidrro_pins.py emit-c from: %s. Do not edit; rescan instead.' % ' '.join(r['build'] for r in rows),
           '// Each runtime build adds its own images and sites; mldr binds only the images whose file (or cached image)',
           '// authenticates, so only the running build\'s rows ever bind.',
           '#define TPIDRRO_GEN_BUILDS "%s"' % ' '.join(r['build'] for r in rows),
           '#define TPIDRRO_GEN_IMAGE_COUNT %d' % sum(len(r['images']) for r in rows),
           '#define TPIDRRO_GEN_SITE_COUNT %d' % sum(len(r['sites']) for r in rows),
           '// images, indexed from TPIDRRO_GEN_IMAGE0 (the hand-pinned images come first)',
           '#define TPIDRRO_GEN_IMAGES \\']
    base, sites = 0, []
    for r in rows:
        for im in r['images']:
            out.append('\t{ "%s", "%s", \\\n\t  %s, \\\n\t  %s, %d }, \\' % (im['name'], im['root_path'], c_bytes(im['sha256']),
                                                                       c_bytes(im['uuid'].replace('-', '').lower()), im['filetype']))
        for s in r['sites']:
            sites.append((r['build'], base + s['image'], s))
        base += len(r['images'])
    out.append('')
    out.append('// sites: { name, image (relative to TPIDRRO_GEN_IMAGE0), first, words, nwords, base_reg, mask, imm, index_reg, index_shift, index_from_x0, role }')
    out.append('#define TPIDRRO_GEN_SITES \\')
    for build, img, s in sites:
        name, words, breg, mask, imm, ireg, ishift, ix0 = ROLES[s['role']]
        out.append('\t{ "%s", TPIDRRO_GEN_IMAGE0 + %d, 0x%x, { %s }, %d, %d, 0x%016xull, (uint64_t) %d, %d, %d, %d, %d }, /* %s */ \\'
                   % (name, img, s['first'], ', '.join('0x%08x' % w for w in words), len(words), breg, mask, imm, ireg, ishift, ix0,
                      ROLE_ID[s['role']], build))
    out.append('')
    sys.stdout.write('\n'.join(out) + '\n')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    s = sub.add_parser('scan')
    s.add_argument('--build', required=True)
    s.add_argument('--runtime-root', required=True)
    s.add_argument('--cache-dir')
    e = sub.add_parser('emit-c')
    e.add_argument('rows', nargs='+')
    a = ap.parse_args()
    {'scan': scan, 'emit-c': emit_c}[a.cmd](a)


if __name__ == '__main__':
    main()
