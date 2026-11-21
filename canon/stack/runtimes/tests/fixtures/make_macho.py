#!/usr/bin/env python3
"""Build a synthetic thin arm64 Mach-O for anchor tests. No Apple bytes.

The image carries an LC_UUID, one __TEXT,__text section with a byte pattern, and an optional
LC_SYMTAB with named symbols. It is deliberately minimal and valid enough for
``runtime_anchor_scan.py`` to parse as a real image.

    python3 make_macho.py OUT --uuid 00112233... --pattern d100c3ff... --offset 0x1000

Used from tests by importing :func:`build_image`.
"""
from __future__ import annotations

import argparse
import struct

MH_MAGIC_64 = 0xfeedfacf
CPU_TYPE_ARM64 = 0x0100000c
MH_DYLIB = 6
PAGE = 0x4000


def _align(n: int, a: int) -> int:
    return (n + a - 1) // a * a


def build_image(path, *, uuid_hex: str, pattern: bytes = b'', pattern_offset: int = 0x1000,
                symbol: str | None = 'marker', extra_symbols: dict[str, int] | None = None,
                base: int = 0, filetype: int = MH_DYLIB) -> dict:
    """Write the image and return the facts a test wants to assert against."""
    if len(uuid_hex) != 32:
        raise ValueError('uuid_hex must be 32 hex chars')
    uuid = bytes.fromhex(uuid_hex)
    symbols = {}
    if symbol:
        symbols[symbol] = base + pattern_offset
    for name, off in (extra_symbols or {}).items():
        symbols[name] = base + off

    # load commands
    lc_uuid = struct.pack('<II16s', 0x1b, 24, uuid)
    nsects = 1
    lc_seg_size = 72 + 80 * nsects
    ncmds = 2 + (1 if symbols else 0)
    sizeofcmds = len(lc_uuid) + lc_seg_size + (24 if symbols else 0)
    body_start = 32 + sizeofcmds
    pattern_offset = max(pattern_offset, _align(body_start, 16))
    data_end = pattern_offset + len(pattern)
    symoff = _align(data_end, 8)
    strtab = b'\0' + b'\0'.join(n.encode('ascii') for n in symbols) + (b'\0' if symbols else b'')
    stroff = symoff + 16 * len(symbols)
    file_size = stroff + len(strtab)
    vmsize = max(PAGE, _align(file_size, PAGE))
    end = base + max(file_size, pattern_offset + len(pattern))
    vmsize = max(vmsize, _align(end - base, PAGE))

    segname = b'__TEXT'.ljust(16, b'\0')
    sectname = b'__text'.ljust(16, b'\0')
    lc_seg = struct.pack('<II16sQQQQiiII', 0x19, lc_seg_size, segname,
                         base, vmsize, 0, file_size, 5, 5, nsects, 0)
    lc_seg += struct.pack('<16s16sQQIIIIIIII', sectname, segname,
                          base + pattern_offset, len(pattern), pattern_offset,
                          2, 0, 0, 0x80000400, 0, 0, 0)
    header = struct.pack('<IiiIIIII', MH_MAGIC_64, CPU_TYPE_ARM64, 0, filetype,
                         ncmds, sizeofcmds, 0, 0)
    blob = bytearray(file_size)
    blob[0:len(header)] = header
    off = 32
    blob[off:off + len(lc_uuid)] = lc_uuid
    off += len(lc_uuid)
    blob[off:off + len(lc_seg)] = lc_seg
    off += len(lc_seg)
    if symbols:
        lc_sym = struct.pack('<IIIIII', 0x2, 24, symoff, len(symbols), stroff, len(strtab))
        blob[off:off + len(lc_sym)] = lc_sym
        strx = 1
        for i, (name, value) in enumerate(symbols.items()):
            n_strx = strx
            blob[symoff + 16 * i:symoff + 16 * (i + 1)] = struct.pack(
                '<IBBHQ', n_strx, 0x0f, 1, 0, value)     # N_SECT | N_EXT
            strx += len(name) + 1
        blob[stroff:stroff + len(strtab)] = strtab
    blob[pattern_offset:pattern_offset + len(pattern)] = pattern

    with open(path, 'wb') as f:
        f.write(blob)
    return {'path': str(path), 'uuid': uuid_hex, 'pattern_offset': pattern_offset,
            'base': base, 'symbols': symbols, 'bytes': len(blob)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description='Write a synthetic arm64 Mach-O for anchor tests.')
    ap.add_argument('out')
    ap.add_argument('--uuid', required=True)
    ap.add_argument('--pattern', default='', help='hex words, e.g. "d100c3ff a9014ff4"')
    ap.add_argument('--offset', default='0x1000')
    ap.add_argument('--symbol', default='marker')
    ap.add_argument('--base', default='0')
    a = ap.parse_args(argv)
    pattern = b''.join(struct.pack('<I', int(w, 16)) for w in a.pattern.split())
    info = build_image(a.out, uuid_hex=a.uuid, pattern=pattern, pattern_offset=int(a.offset, 16),
                       symbol=a.symbol or None, base=int(a.base, 0))
    print(info)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())