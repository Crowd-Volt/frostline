#!/usr/bin/env python3
"""Patch-anchor and version-audit scanner for Frostline runtime descriptors.

Two checks, both driven by ``canon/stack/runtimes/<key>.json``:

``verify``
    Structural validation of the descriptor, then anchor resolution against Mach-O images when
    ``--image LIB=PATH`` is given (repeatable).  In CI the images are the synthetic fixtures in
    ``tests/fixtures``; on a lab box they are the genuine RuntimeRoot frameworks.  With no
    images the anchors are reported ``unverified`` — the tool never claims a pass it did not
    earn.  ``--check-sources`` (default on) also proves each anchor's ``source: path:line``
    exists and still contains its ``offset_hint_hex``.

``resolve``
    Find each anchor's site in an image from its symbol (plus ``symbol_offset``) or its pattern, never from
    its hint; ``--anchors-from`` starts a new runtime from another descriptor's anchors, ``--cache-dir`` reads
    images that exist only in a dyld_sim shared cache, ``--write`` stores the resolved anchors.

``emit-c``
    The GENERATED anchor table in each C file an anchor names (``c: {file, name}``): one row per runtime,
    keyed by the loaded image's LC_UUID (the tpidrro_pins.py emit-c pattern, D227). ``--write`` rewrites
    the blocks, ``--check`` fails when a block and the descriptors disagree.

``audit``
    Version/offset drift against a checked-in baseline
    (``version-audit-baseline.json``).  Any new hard-coded ``26.5`` / ``23F77`` / raw ``0x…``
    in production code is a violation; entries that disappeared are reported ``stale`` so the
    migration can shrink the list.  ``--write`` regenerates the baseline.

Exit codes: 0 ok, 1 a violation, 2 could not run.

    python3 canon/stack/runtimes/runtime_anchor_scan.py verify
    python3 canon/stack/runtimes/runtime_anchor_scan.py verify --image UIKitCore=/tmp/UIKitCore
    python3 canon/stack/runtimes/runtime_anchor_scan.py audit
    python3 canon/stack/runtimes/runtime_anchor_scan.py audit --write

No Apple files are committed: the scanner reads a Mach-O only when an image is supplied, and the committed
fixtures are synthetic.
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import re
import struct
import sys
from collections.abc import Iterator
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(HERE))

import runtime_descriptor as RD   # noqa: E402

BASELINE_NAME = 'version-audit-baseline.json'
BASELINE_KIND = 'frostline-version-audit-baseline'
PAGE = 0x4000

LC_SEGMENT_64 = 0x19
LC_SYMTAB = 0x2
LC_UUID = 0x1b
LC_DYLD_CHAINED_FIXUPS = 0x80000034
MH_MAGIC_64 = 0xfeedfacf
CPU_SUBTYPE_ARM64E = 2
DYLD_CHAINED_PTR_64_OFFSET = 6

MAX_OBJC_SLOTS = 262144
MAX_OBJC_CLASSES = 65536
MAX_OBJC_LIST_METHODS = 65536
MAX_OBJC_TOTAL_METHODS = 262144
_CPP_IDENT_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')


class ScanError(Exception):
    """The scanner cannot read an input (bad descriptor, bad Mach-O, missing baseline)."""


# ---------------------------------------------------------------------------------------------
# Mach-O


def parse_macho(path: str | Path) -> dict:
    """Parse a thin 64-bit little-endian Mach-O into UUID, segments, sections and symbols.

    Returns ``file``, ``bytes``, ``sha256``, ``uuid`` (bytes|None), ``image_base``, ``segments``,
    ``sections``, ``symbols`` (name -> VM address).
    """
    p = Path(path)
    try:
        data = p.read_bytes()
    except OSError as e:
        raise ScanError('cannot read image %s: %s' % (p, e)) from e
    if len(data) < 32:
        raise ScanError('%s: too short for a Mach-O header' % p)
    magic, cputype, cpusubtype = struct.unpack_from('<Iii', data, 0)
    if magic != MH_MAGIC_64:
        raise ScanError('%s: not a thin 64-bit little-endian Mach-O (magic 0x%x)' % (p, magic))
    ncmds, sizeofcmds = struct.unpack_from('<II', data, 16)
    off = 32
    command_end = off + sizeofcmds
    if command_end > len(data):
        raise ScanError('%s: load commands past end' % p)
    uuid = None
    segments: list[dict] = []
    sections: list[dict] = []
    symtab = None
    chained_fixups_cmd = None
    for _ in range(ncmds):
        if off + 8 > command_end:
            raise ScanError('%s: load command past end' % p)
        cmd, size = struct.unpack_from('<II', data, off)
        if size < 8 or off + size > command_end:
            raise ScanError('%s: bad load command size %d' % (p, size))
        if cmd == LC_UUID:
            if size < 24:
                raise ScanError('%s: LC_UUID too short' % p)
            uuid = data[off + 8:off + 24]
        elif cmd == LC_SEGMENT_64:
            if size < 72:
                raise ScanError('%s: LC_SEGMENT_64 too short' % p)
            (segname_raw, vmaddr, vmsize, fileoff, filesize,
             maxprot, initprot, nsects, flags) = struct.unpack_from('<16sQQQQiiII', data, off + 8)
            segname = segname_raw.split(b'\0', 1)[0].decode('ascii', 'replace')
            segments.append({'name': segname, 'vmaddr': vmaddr, 'vmsize': vmsize,
                             'fileoff': fileoff, 'filesize': filesize})
            so = off + 72
            for _s in range(nsects):
                if so + 80 > off + size:
                    raise ScanError('%s: section past segment command' % p)
                (sectname_raw, seg_raw, addr, sect_size, s_off, align,
                 reloff, nreloc, s_flags, r1, r2, r3) = struct.unpack_from('<16s16sQQIIIIIIII', data, so)
                sections.append({'name': sectname_raw.split(b'\0', 1)[0].decode('ascii', 'replace'),
                                 'segment': seg_raw.split(b'\0', 1)[0].decode('ascii', 'replace'),
                                 'addr': addr, 'size': sect_size, 'offset': s_off})
                so += 80
        elif cmd == LC_SYMTAB:
            if size < 24:
                raise ScanError('%s: LC_SYMTAB too short' % p)
            symtab = struct.unpack_from('<IIII', data, off + 8)
        elif cmd == LC_DYLD_CHAINED_FIXUPS:
            if size < 16:
                raise ScanError('%s: LC_DYLD_CHAINED_FIXUPS too short' % p)
            chained_fixups_cmd = struct.unpack_from('<II', data, off + 8)
        off += size

    chained_fixups = _parse_chained_fixups(data, chained_fixups_cmd) if chained_fixups_cmd is not None else None

    symbols: dict[str, int] = {}
    if symtab is not None:
        symoff, nsyms, stroff, strsize = symtab
        for name, value in _nlist_symbols(data[symoff:symoff + 16 * nsyms], data[stroff:stroff + strsize], nsyms):
            symbols.setdefault(name, value)

    text = next((s for s in segments if s['name'] == '__TEXT'), None)
    base = text['vmaddr'] if text else (min((s['vmaddr'] for s in segments), default=0))
    return {
        'file': str(p),
        'bytes': len(data),
        'sha256': hashlib.sha256(data).hexdigest(),
        'uuid': uuid,
        'cputype': cputype,
        'cpusubtype': cpusubtype,
        'chained_fixups': chained_fixups,
        'image_base': base,
        'segments': segments,
        'sections': sections,
        'symbols': symbols,
        'data': data,
    }


def _nlist_symbols(table: bytes, names: bytes, count: int) -> Iterator[tuple[str, int]]:
    """(name, address) of every defined symbol of an LC_SYMTAB: ``table`` its nlist_64 rows, ``names`` its strings."""
    for i in range(min(count, len(table) // 16)):
        n_strx, n_type, _sect, _desc, n_value = struct.unpack_from('<IBBHQ', table, 16 * i)
        if n_strx == 0 or n_strx >= len(names) or (n_type & 0x0e) not in (0x02, 0x0e):    # N_ABS / N_SECT
            continue
        end = names.find(b'\0', n_strx)
        name = names[n_strx:end].decode('ascii', 'replace') if end > n_strx else ''
        if name:
            yield name, n_value


def _parse_chained_fixups(data: bytes, cmd: tuple[int, int]) -> dict:
    """Decode LC_DYLD_CHAINED_FIXUPS segment pointer formats (mach-o/fixup-chains.h)."""
    dataoff, datasize = cmd
    end = dataoff + datasize
    if datasize < 28 or end > len(data):
        return {'formats': [], 'error': 'LC_DYLD_CHAINED_FIXUPS header is truncated'}
    fixups_version, starts_offset = struct.unpack_from('<II', data, dataoff)
    if fixups_version != 0:
        return {'formats': [], 'error': 'unsupported LC_DYLD_CHAINED_FIXUPS version %d' % fixups_version}
    starts_base = dataoff + starts_offset
    if starts_offset < 28 or starts_base + 4 > end:
        return {'formats': [], 'error': 'LC_DYLD_CHAINED_FIXUPS starts table is truncated'}
    (seg_count,) = struct.unpack_from('<I', data, starts_base)
    if starts_base + 4 + 4 * seg_count > end:
        return {'formats': [], 'error': 'LC_DYLD_CHAINED_FIXUPS segment offsets are truncated'}
    formats: set[int] = set()
    for i in range(seg_count):
        (seg_off,) = struct.unpack_from('<I', data, starts_base + 4 + 4 * i)
        if seg_off == 0:
            continue
        pos = starts_base + seg_off
        if pos + 22 > end:
            return {'formats': [], 'error': 'LC_DYLD_CHAINED_FIXUPS segment info is truncated'}
        seg_size, _page_size, pointer_format = struct.unpack_from('<IHH', data, pos)
        if seg_size < 22 or pos + seg_size > end:
            return {'formats': [], 'error': 'LC_DYLD_CHAINED_FIXUPS segment info extends past command'}
        formats.add(pointer_format)
    return {'formats': sorted(formats), 'error': None}


def vm_to_file_range(image: dict, addr: int, size: int) -> int | None:
    """Map ``[addr, addr + size)`` to a file offset within one file-backed segment."""
    if size <= 0 or addr < 0:
        return None
    data_len = len(image['data'])
    for s in image['segments']:
        mapped = min(s['vmsize'], s['filesize'])
        if mapped <= 0:
            continue
        seg_start = s['vmaddr']
        seg_end = seg_start + mapped
        if seg_start <= addr and addr + size <= seg_end:
            off = s['fileoff'] + (addr - seg_start)
            if 0 <= off and off + size <= data_len:
                return off
    return None


def _segment_file_span(image: dict, addr: int) -> tuple[int, int] | None:
    """Return ``(file_off, file_end)`` within the single file-backed segment containing ``addr``."""
    if addr < 0:
        return None
    data_len = len(image['data'])
    for s in image['segments']:
        mapped = min(s['vmsize'], s['filesize'])
        if mapped <= 0:
            continue
        seg_start = s['vmaddr']
        seg_end = seg_start + mapped
        if seg_start <= addr < seg_end:
            off = s['fileoff'] + (addr - seg_start)
            end = min(s['fileoff'] + mapped, data_len)
            if 0 <= off < end:
                return off, end
    return None


def vm_to_file(image: dict, addr: int) -> int | None:
    return vm_to_file_range(image, addr, 1)


def file_to_vm(image: dict, off: int) -> int | None:
    for s in image['segments']:
        if s['fileoff'] <= off < s['fileoff'] + s['filesize']:
            return s['vmaddr'] + (off - s['fileoff'])
    return None


def text_sections(image):
    return [sec for sec in image['sections'] if sec['segment'] == '__TEXT' and sec['name'] == '__text']


def text_contains(image, offset, size):
    return offset % 4 == 0 and any(sec['offset'] <= offset and offset + size <= sec['offset'] + sec['size']
                                  for sec in text_sections(image)) and offset + size <= len(image['data'])


def find_all(image, needle):
    data = image['data']
    for sec in text_sections(image):
        start, end = sec['offset'], sec['offset'] + sec['size']
        while (hit := data.find(needle, start, end)) >= 0:
            if hit % 4 == 0:
                yield hit
            start = hit + 1


def resolve_symbol(image: dict, sym: str | None, *, mangled: str | None = None) -> tuple[int | None, str | None]:
    """Resolve a symbol from LC_SYMTAB.

    Returns ``(vm_addr, error)``. Supports exact names, explicit ``symbol_mangled`` names, Mach-O
    leading-underscore C names, and unambiguous Itanium C++ nested-name matches (``A::B::fn``).
    Overloaded C++ matches at distinct addresses return an error rather than guessing.
    """
    syms = image.get('symbols') or {}
    if mangled:
        if mangled in syms:
            return syms[mangled], None
        if not mangled.startswith('_') and ('_' + mangled) in syms:
            return syms['_' + mangled], None
        return None, None
    if not sym:
        return None, None
    if sym in syms:
        return syms[sym], None
    if '::' in sym:
        parts = sym.split('::')
        if all(_CPP_IDENT_RE.fullmatch(part) for part in parts):
            nested = ''.join('%d%s' % (len(part), re.escape(part)) for part in parts)
            rx = re.compile(r'^_?_ZN[rVK]*' + nested + r'E')
            matches = [(name, addr) for name, addr in syms.items() if rx.match(name)]
            addrs = sorted({addr for _, addr in matches})
            if len(addrs) == 1:
                return addrs[0], None
            if len(addrs) > 1:
                names = ', '.join(sorted(name for name, _ in matches)[:4])
                return None, 'ambiguous C++ symbol %s matched %d addresses (%s)' % (sym, len(addrs), names)
        return None, None
    if not sym.startswith(('_', '-', '+')):
        return syms.get('_' + sym), None
    return None, None


def _objc_pointer_mode(image: dict) -> tuple[str | None, str | None]:
    """Return ``(mode, error)`` for supported Objective-C pointer formats.

    Supported formats:
    - ``plain``: direct 64-bit VM addresses on non-arm64e images without ``LC_DYLD_CHAINED_FIXUPS``.
    - ``chained_64_offset``: ``DYLD_CHAINED_PTR_64_OFFSET`` (format 6) on non-arm64e images.
    """
    if (image.get('cpusubtype', 0) & 0xff) == CPU_SUBTYPE_ARM64E:
        return None, 'arm64e pointer authentication format is not supported'
    cf = image.get('chained_fixups')
    if cf is not None:
        if cf.get('error'):
            return None, cf['error']
        unsupported = [fmt for fmt in cf.get('formats', ()) if fmt != DYLD_CHAINED_PTR_64_OFFSET]
        if unsupported:
            return None, 'unsupported dyld chained pointer format(s): %s' % unsupported
        return 'chained_64_offset', None
    return 'plain', None


def _decode_objc_ptr(image: dict, raw: int, ptr_mode: str, *, allow_zero: bool = True) -> tuple[int | None, str | None]:
    if raw == 0:
        return (None, None) if allow_zero else (None, 'null Objective-C pointer')
    if ptr_mode == 'plain':
        if vm_to_file(image, raw) is None:
            return None, 'unsupported or unmapped Objective-C pointer 0x%x' % raw
        return raw, None
    if ptr_mode == 'chained_64_offset':
        if raw & (1 << 63):
            return None, 'unresolved external bind pointer 0x%x' % raw
        high8 = (raw >> 36) & 0xff
        reserved = (raw >> 44) & 0x7f
        if high8 != 0 or reserved != 0:
            return None, 'unsupported chained pointer encoding 0x%x' % raw
        target = image['image_base'] + (raw & ((1 << 36) - 1))
        if vm_to_file(image, target) is None:
            return None, 'chained pointer target 0x%x is outside file-backed segments' % target
        return target, None
    return None, 'unsupported pointer mode %r' % (ptr_mode,)


def _read_cstr(image: dict, vm_addr: int | None, *, limit: int = 256) -> str | None:
    if vm_addr is None:
        return None
    span = _segment_file_span(image, vm_addr)
    if span is None:
        return None
    off, seg_end = span
    data = image['data']
    end = data.find(b'\0', off, min(seg_end, off + limit))
    if end <= off:
        return None
    raw = data[off:end]
    if any(b < 0x20 or b >= 0x7f for b in raw):
        return None
    return raw.decode('ascii')


def _class_ro_info(image: dict, class_vm: int, ptr_mode: str):
    """Return ``((isa_raw, flags, name, base_methods_vm), error)`` for an ``objc_class``."""
    off = vm_to_file_range(image, class_vm, 40)
    if off is None:
        return None, 'truncated Objective-C class_t record'
    data = image['data']
    isa_raw, _super, _cache, _vtable, data_raw = struct.unpack_from('<QQQQQ', data, off)
    if data_raw & 0x3:
        return None, 'Swift class metadata (class_t.data flags 0x%x) is not supported' % (data_raw & 0x3)
    if data_raw & 0x7:
        return None, 'unsupported Objective-C class_t.data tag bits 0x%x' % (data_raw & 0x7)
    ro_vm, err = _decode_objc_ptr(image, data_raw, ptr_mode, allow_zero=False)
    if err is not None:
        return None, err
    ro_off = vm_to_file_range(image, ro_vm, 72)
    if ro_off is None:
        return None, 'truncated Objective-C class_ro_t record'
    flags, _istart, _isize, _res, _ivar_layout, name_raw, methods_raw = struct.unpack_from('<IIIIQQQ', data, ro_off)
    if name_raw == 0:
        return None, 'lazily named or unnamed Objective-C class is not supported'
    name_vm, err = _decode_objc_ptr(image, name_raw, ptr_mode, allow_zero=False)
    if err is not None:
        return None, err
    name = _read_cstr(image, name_vm)
    if name is None:
        return None, 'unreadable Objective-C class name'
    if methods_raw & 1:
        return None, 'relative Objective-C method-list array is not supported'
    methods_vm, err = _decode_objc_ptr(image, methods_raw, ptr_mode, allow_zero=True)
    if err is not None:
        return None, err
    return (isa_raw, flags, name, methods_vm), None


def _walk_method_list(image: dict, list_vm: int | None, ptr_mode: str, *, kind: str, owner: str,
                      seen_lists: set, budget: dict, on_method) -> str | None:
    if list_vm is None:
        return None
    key = (kind, owner, list_vm)
    if key in seen_lists:
        return None
    seen_lists.add(key)
    off = vm_to_file_range(image, list_vm, 8)
    if off is None:
        return 'truncated Objective-C method_list_t header'
    data = image['data']
    flags_entsize, count = struct.unpack_from('<II', data, off)
    is_small = bool(flags_entsize & 0x80000000)
    is_small_direct = bool(flags_entsize & 0x40000000)
    unknown_flags = flags_entsize & 0x3fff0000
    if unknown_flags:
        return 'unsupported Objective-C method_list_t flags 0x%x' % unknown_flags
    entsize = flags_entsize & 0x0000fffc
    min_size = 12 if is_small else 24
    if entsize < min_size:
        return 'invalid Objective-C method_list_t entry size %d' % entsize
    if count == 0:
        return None
    if count > budget['max_list_methods'] or budget['methods'] + count > budget['max_total_methods']:
        return 'Objective-C method count exceeded parser work cap'
    total_size = 8 + count * entsize
    if vm_to_file_range(image, list_vm, total_size) is None:
        return 'truncated Objective-C method_list_t (%d entries exceed segment bounds)' % count
    budget['lists'] += 1
    pos = off + 8
    entry_vm = list_vm + 8
    for _ in range(count):
        budget['methods'] += 1
        if is_small:
            rel_name, rel_type, rel_imp = struct.unpack_from('<iii', data, pos)
            name_vm = entry_vm + rel_name
            type_vm = entry_vm + 4 + rel_type
            imp_vm = entry_vm + 8 + rel_imp
            if vm_to_file_range(image, type_vm, 1) is None or vm_to_file_range(image, imp_vm, 4) is None:
                return 'Objective-C small method entry points outside file-backed segments'
            if is_small_direct:
                sel = _read_cstr(image, name_vm)
                if sel is None:
                    return 'unreadable direct Objective-C selector string'
            else:
                selref_off = vm_to_file_range(image, name_vm, 8)
                if selref_off is None:
                    return 'Objective-C selector reference is outside file-backed segments'
                (slot,) = struct.unpack_from('<Q', data, selref_off)
                sel_vm, err = _decode_objc_ptr(image, slot, ptr_mode, allow_zero=False)
                if err is not None:
                    return err
                sel = _read_cstr(image, sel_vm)
                if sel is None:
                    return 'unreadable indirect Objective-C selector string'
            on_method(kind, owner, sel, imp_vm)
        else:
            raw_name, raw_type, raw_imp = struct.unpack_from('<QQQ', data, pos)
            name_vm, err = _decode_objc_ptr(image, raw_name, ptr_mode, allow_zero=False)
            if err is not None:
                return err
            type_vm, err = _decode_objc_ptr(image, raw_type, ptr_mode, allow_zero=False)
            if err is not None:
                return err
            imp_vm, err = _decode_objc_ptr(image, raw_imp, ptr_mode, allow_zero=False)
            if err is not None:
                return err
            if vm_to_file_range(image, type_vm, 1) is None or vm_to_file_range(image, imp_vm, 4) is None:
                return 'Objective-C method entry points outside file-backed segments'
            sel = _read_cstr(image, name_vm)
            if sel is None:
                return 'unreadable Objective-C selector string'
            on_method(kind, owner, sel, imp_vm)
        pos += entsize
        entry_vm += entsize
    return None


def scan_objc_metadata(
    image: dict,
    on_method,
    *,
    max_slots: int = MAX_OBJC_SLOTS,
    max_classes: int = MAX_OBJC_CLASSES,
    max_list_methods: int = MAX_OBJC_LIST_METHODS,
    max_total_methods: int = MAX_OBJC_TOTAL_METHODS,
) -> dict:
    """Walk bounded, deduplicated Objective-C class and category metadata.

    Invokes ``on_method(kind, cls, sel, imp)`` for each decoded method where ``kind`` is ``'-'``
    (instance) or ``'+'`` (class). Any unsupported pointer format, Swift class/stub, imported
    category owner, truncated record/list, or work-cap overflow sets ``incomplete`` so callers
    report ``unverified`` rather than a partial result.
    """
    ptr_mode, mode_err = _objc_pointer_mode(image)
    if mode_err is not None:
        return {'has_metadata': False, 'incomplete': mode_err,
                'stats': {'classes': 0, 'categories': 0, 'lists': 0, 'methods': 0}}
    data = image['data']
    has_metadata = False
    seen_classes: set[int] = set()
    seen_categories: set[int] = set()
    seen_lists: set[tuple[str, str, int]] = set()
    budget = {
        'slots': 0,
        'lists': 0,
        'methods': 0,
        'max_list_methods': max_list_methods,
        'max_total_methods': max_total_methods,
    }

    def result(incomplete: str | None = None) -> dict:
        return {
            'has_metadata': has_metadata,
            'incomplete': incomplete,
            'stats': {
                'classes': len(seen_classes),
                'categories': len(seen_categories),
                'lists': budget['lists'],
                'methods': budget['methods'],
            },
        }

    for sec in image['sections']:
        if sec['name'] == '__objc_catlist2':
            if sec['size'] > 0:
                return result('__objc_catlist2 Swift category stubs are not supported')
            continue
        if sec['name'] not in ('__objc_classlist', '__objc_catlist'):
            continue
        if sec['size'] == 0:
            continue
        sec_off = vm_to_file_range(image, sec['addr'], sec['size'])
        if sec_off is None or sec_off != sec['offset'] or sec['size'] % 8 != 0:
            return result('truncated or misaligned %s section' % sec['name'])
        slots = sec['size'] // 8
        if budget['slots'] + slots > max_slots:
            return result('Objective-C %s exceeded parser slot cap' % sec['name'])
        budget['slots'] += slots
        start = sec_off
        end = start + sec['size']

        if sec['name'] == '__objc_classlist':
            for off in range(start, end, 8):
                (cls_raw,) = struct.unpack_from('<Q', data, off)
                cls_vm, err = _decode_objc_ptr(image, cls_raw, ptr_mode, allow_zero=False)
                if err is not None:
                    return result(err)
                if cls_vm in seen_classes:
                    continue
                if len(seen_classes) >= max_classes:
                    return result('Objective-C class count exceeded parser work cap')
                seen_classes.add(cls_vm)
                info, err = _class_ro_info(image, cls_vm, ptr_mode)
                if err is not None:
                    return result(err)
                isa_raw, flags, cls_name, methods_vm = info
                if flags & 1:
                    return result('__objc_classlist entry points to a metaclass')
                has_metadata = True
                err = _walk_method_list(image, methods_vm, ptr_mode, kind='-', owner=cls_name,
                                        seen_lists=seen_lists, budget=budget, on_method=on_method)
                if err is not None:
                    return result(err)
                if isa_raw != 0:
                    meta_vm, err = _decode_objc_ptr(image, isa_raw, ptr_mode, allow_zero=False)
                    if err is not None:
                        return result(err)
                    if meta_vm != cls_vm:
                        meta_info, err = _class_ro_info(image, meta_vm, ptr_mode)
                        if err is not None:
                            return result(err)
                        _m_isa, m_flags, m_name, m_methods_vm = meta_info
                        if not (m_flags & 1):
                            return result('Objective-C class isa does not point to a metaclass')
                        owner = m_name or cls_name
                        err = _walk_method_list(image, m_methods_vm, ptr_mode, kind='+', owner=owner,
                                                seen_lists=seen_lists, budget=budget, on_method=on_method)
                        if err is not None:
                            return result(err)
        else:
            for off in range(start, end, 8):
                (cat_raw,) = struct.unpack_from('<Q', data, off)
                cat_vm, err = _decode_objc_ptr(image, cat_raw, ptr_mode, allow_zero=False)
                if err is not None:
                    return result(err)
                if cat_vm in seen_categories:
                    continue
                if len(seen_categories) >= max_classes:
                    return result('Objective-C category count exceeded parser work cap')
                seen_categories.add(cat_vm)
                cat_off = vm_to_file_range(image, cat_vm, 48)
                if cat_off is None:
                    return result('truncated Objective-C category_t record')
                _cat_name, cls_raw, inst_raw, cls_m_raw = struct.unpack_from('<QQQQ', data, cat_off)
                if cls_raw == 0:
                    return result('unresolved or imported Objective-C category owner')
                cls_vm, err = _decode_objc_ptr(image, cls_raw, ptr_mode, allow_zero=False)
                if err is not None:
                    return result('unresolved or imported Objective-C category owner: %s' % err)
                info, err = _class_ro_info(image, cls_vm, ptr_mode)
                if err is not None:
                    return result(err)
                if info[1] & 1:
                    return result('Objective-C category owner points to a metaclass')
                cls_name = info[2]
                has_metadata = True
                inst_vm, err = _decode_objc_ptr(image, inst_raw, ptr_mode, allow_zero=True)
                if err is not None:
                    return result(err)
                cls_m_vm, err = _decode_objc_ptr(image, cls_m_raw, ptr_mode, allow_zero=True)
                if err is not None:
                    return result(err)
                err = _walk_method_list(image, inst_vm, ptr_mode, kind='-', owner=cls_name,
                                        seen_lists=seen_lists, budget=budget, on_method=on_method)
                if err is not None:
                    return result(err)
                err = _walk_method_list(image, cls_m_vm, ptr_mode, kind='+', owner=cls_name,
                                        seen_lists=seen_lists, budget=budget, on_method=on_method)
                if err is not None:
                    return result(err)

    return result(None)


def verify_objc_method(image: dict, symbol: str | None, address: int) -> tuple[str, str]:
    """Verify a stripped Objective-C method anchor with owner-class and method-kind evidence."""
    match = re.fullmatch(r'([+-])\[([^ \]]+) ([^ \]]+)\]', symbol or '')
    if not match:
        return 'fail', 'symbol %r is not an Objective-C method name' % (symbol,)
    want_kind, want_cls, want_sel = match.groups()
    exact_match = False
    same_method_imp: int | None = None
    at_imp: set[str] = set()

    def on_method(kind: str, cls: str, sel: str, imp: int) -> None:
        nonlocal exact_match, same_method_imp
        if (kind, cls, sel) == (want_kind, want_cls, want_sel):
            if imp == address:
                exact_match = True
            elif same_method_imp is None:
                same_method_imp = imp
        elif imp == address and len(at_imp) < 8:
            at_imp.add('%s[%s %s]' % (kind, cls, sel))

    scan = scan_objc_metadata(image, on_method)
    if scan['incomplete'] is not None:
        return 'unverified', scan['incomplete']
    if not scan['has_metadata']:
        return 'unverified', 'no Objective-C class metadata to verify owner and method kind for %s' % symbol
    if exact_match:
        return 'pass', 'Objective-C class metadata (%s[%s %s])' % (want_kind, want_cls, want_sel)
    if same_method_imp is not None:
        return 'fail', 'Objective-C %s resolved at 0x%x != hint 0x%x' % (
            symbol, same_method_imp - image['image_base'], address - image['image_base'])
    if at_imp:
        return 'fail', 'Objective-C metadata at 0x%x belongs to %s, not %s' % (
            address - image['image_base'], ', '.join(sorted(at_imp)), symbol)
    return 'fail', 'Objective-C class metadata has no binding for %s at 0x%x' % (
        symbol, address - image['image_base'])


def pattern_bytes(anchor: dict) -> bytes | None:
    """The literal byte pattern of an anchor, or None when it only carries a SHA-256."""
    words = anchor.get('pattern_hex')
    if not words:
        return None
    out = bytearray()
    for w in words.split():
        out += struct.pack('<I', int(w, 16))
    return bytes(out)


# ---------------------------------------------------------------------------------------------
# Anchor verification


def _finding(anchor: dict, status: str, detail: str) -> dict:
    return {'id': anchor.get('id', '?'), 'status': status, 'detail': detail}


def verify_anchor(anchor: dict, image: dict | None) -> dict:
    """Resolve one anchor against an image (or structurally when image is None)."""
    if image is None:
        return _finding(anchor, 'unverified', 'no image supplied')
    if anchor.get('uuid') is not None:
        got = image.get('uuid')
        if got is None:
            return _finding(anchor, 'fail', 'image has no LC_UUID')
        if got.hex() != anchor['uuid']:
            return _finding(anchor, 'fail', 'LC_UUID %s != %s' % (got.hex(), anchor['uuid']))
    if anchor.get('image_sha256') is not None and image['sha256'] != anchor['image_sha256']:
        return _finding(anchor, 'fail', 'image sha256 %s != %s' % (image['sha256'], anchor['image_sha256']))

    kind = anchor['kind']
    site_position = anchor.get('site_position', 'entry')
    site_type = anchor.get('site_type', 'code')
    sym_delta = anchor.get('symbol_offset')
    hint = anchor.get('offset_hint')
    address = image['image_base'] + hint if hint is not None else None
    sym = anchor.get('symbol')
    vm_symbol, sym_err = resolve_symbol(image, sym, mangled=anchor.get('symbol_mangled'))
    if sym_err is not None:
        return _finding(anchor, 'fail', sym_err)
    if kind == 'symbol_pattern' and vm_symbol is None and not (anchor.get('uuid') or anchor.get('image_sha256')):
        return _finding(anchor, 'unverified', 'no symbol table entry for %r' % (sym,))
    pat = pattern_bytes(anchor)
    if pat is not None:
        hits = list(find_all(image, pat))
        if site_position == 'entry' and vm_symbol is not None:
            site_file = vm_to_file_range(image, vm_symbol, len(pat))
            if site_file not in hits:
                return _finding(anchor, 'fail', 'aligned text pattern is not at symbol %s (0x%x)'
                                % (sym, vm_symbol - image['image_base']))
            how = 'symbol+pattern'
        elif address is not None:
            site_file = vm_to_file_range(image, address, len(pat))
            if site_file not in hits:
                return _finding(anchor, 'fail', 'aligned text pattern is not at hint %s' % anchor['offset_hint_hex'])
            how = 'pattern'
        elif site_position == 'interior' and vm_symbol is not None and sym_delta is not None:
            site_file = vm_to_file_range(image, vm_symbol + sym_delta, len(pat))
            if site_file not in hits:
                return _finding(anchor, 'fail', 'aligned text pattern is not at %s+%s'
                                % (sym, anchor.get('symbol_offset_hex') or hex(sym_delta)))
            how = 'symbol+offset+pattern'
        elif len(hits) == 1:
            site_file = hits[0]
            how = 'pattern'
        else:
            return _finding(anchor, 'fail', 'expected one aligned text pattern, found %d' % len(hits))
    elif anchor.get('pattern_sha256') is not None:
        if site_position == 'entry' and vm_symbol is not None:
            target_vm = vm_symbol
            how = 'symbol+site SHA-256'
        elif address is not None:
            target_vm = address
            how = 'site SHA-256'
        elif site_position == 'interior' and vm_symbol is not None and sym_delta is not None:
            target_vm = vm_symbol + sym_delta
            how = 'symbol+offset+site SHA-256'
        else:
            target_vm = None
            how = 'site SHA-256'
        n = anchor.get('pattern_bytes') or 0
        site_file = vm_to_file_range(image, target_vm, n) if (target_vm is not None and n) else None
        if site_file is None or not n or not text_contains(image, site_file, n):
            return _finding(anchor, 'fail', 'SHA-256 site is outside aligned text')
        got = hashlib.sha256(image['data'][site_file:site_file + n]).hexdigest()
        if got != anchor['pattern_sha256']:
            return _finding(anchor, 'fail', 'site sha256 %s != %s' % (got, anchor['pattern_sha256']))
    elif kind == 'image_offset':
        need_bytes = 1 if site_type == 'data' else 4
        site_file = vm_to_file_range(image, address, need_bytes) if address is not None else None
        if site_file is None or (site_type != 'data' and not text_contains(image, site_file, 4)):
            return _finding(anchor, 'fail', 'image offset is outside the expected file-backed region')
        how = 'pinned image and offset'
    elif kind == 'objc_method_offset' and vm_symbol is None:
        site_file = vm_to_file_range(image, address, 4) if address is not None else None
        if site_file is None or not text_contains(image, site_file, 4):
            return _finding(anchor, 'fail', 'Objective-C method offset is outside aligned text')
        status, detail = verify_objc_method(image, sym, address)
        if status != 'pass':
            return _finding(anchor, status, detail)
        how = detail
    elif vm_symbol is not None:
        target_vm = vm_symbol + sym_delta if (site_position == 'interior' and sym_delta is not None) else vm_symbol
        site_file = vm_to_file(image, target_vm)
        how = 'symbol'
    else:
        return _finding(anchor, 'unverified', 'no symbol table entry for %r' % (sym,))

    site_vm = file_to_vm(image, site_file) if site_file is not None else None
    if site_vm is None:
        return _finding(anchor, 'fail', 'site is outside every file-backed segment')
    if vm_symbol is not None and site_type != 'data':
        if site_position == 'entry':
            if site_vm != vm_symbol:
                return _finding(anchor, 'fail', 'resolved offset 0x%x != symbol %s at 0x%x (%s)'
                                % (site_vm - image['image_base'], sym, vm_symbol - image['image_base'], how))
        else:
            if site_vm <= vm_symbol:
                return _finding(anchor, 'fail', 'interior site 0x%x is not after symbol %s at 0x%x'
                                % (site_vm - image['image_base'], sym, vm_symbol - image['image_base']))
            if sym_delta is not None and site_vm - vm_symbol != sym_delta:
                return _finding(anchor, 'fail', 'interior site delta 0x%x != symbol_offset %s from %s'
                                % (site_vm - vm_symbol, anchor.get('symbol_offset_hex') or hex(sym_delta), sym))
            intervening = [name for name, addr in image['symbols'].items() if vm_symbol < addr <= site_vm]
            if intervening:
                return _finding(anchor, 'fail', 'interior site 0x%x is past another symbol %s'
                                % (site_vm - image['image_base'], sorted(intervening)[0]))
    if hint is not None and site_vm != address:
        return _finding(anchor, 'fail', 'resolved offset 0x%x != hint %s (%s)'
                        % (site_vm - image['image_base'], anchor.get('offset_hint_hex'), how))
    return _finding(anchor, 'pass', 'resolved by %s at 0x%x' % (how, site_vm - image['image_base']))


def check_sources(anchor: dict, repo: Path = REPO) -> dict | None:
    """Prove that the anchor's ``source: path:line`` exists and still names its hint."""
    src = anchor.get('source')
    if not src:
        return None
    rel, _, line_s = src.rpartition(':')
    repo = repo.resolve()
    p = (repo / rel).resolve()
    if Path(rel).is_absolute() or not p.is_relative_to(repo):
        return _finding(anchor, 'fail', 'source path is outside the repository')
    if not p.is_file():
        return _finding(anchor, 'fail', 'source file missing: %s' % rel)
    try:
        lines = p.read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError as e:
        return _finding(anchor, 'fail', 'cannot read source %s: %s' % (rel, e))
    try:
        line = int(line_s)
    except ValueError:
        return _finding(anchor, 'fail', 'source line is not a number: %s' % src)
    if line < 1 or line > len(lines):
        return _finding(anchor, 'fail', 'source line %d is past EOF (%d lines)' % (line, len(lines)))
    hint = anchor.get('offset_hint_hex')
    nearby = '\n'.join(lines[max(0, line - 4):line + 3])
    if hint and not re.search(r'(?<![\w])' + re.escape(hint) + r'(?![0-9a-f])', nearby, re.IGNORECASE):
        return _finding(anchor, 'fail', 'source near line %d no longer contains %s' % (line, hint))
    return None


# ---------------------------------------------------------------------------------------------
# Resolve: find each anchor's site in an image from its symbol or pattern, never from its hint

LC_DYLD_INFO_ONLY = 0x80000022
LC_DYLD_EXPORTS_TRIE = 0x80000033
CACHE_BASE = 'dyld_sim_shared_cache_arm64'


def _uleb(buf, p: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        b = buf[p]
        p += 1
        value |= (b & 0x7f) << shift
        if not b & 0x80:
            return value, p
        shift += 7
        if shift > 63:
            raise ScanError('ULEB128 too long')


def _export_trie(buf, off: int, size: int) -> dict[str, int]:
    """Exported names -> image-relative address (re-exports skipped)."""
    out: dict[str, int] = {}
    stack, seen = [(0, '')], set()
    while stack:
        node, prefix = stack.pop()
        if node in seen or node >= size:
            continue
        seen.add(node)
        p = off + node
        term, p = _uleb(buf, p)
        if term:
            flags, q = _uleb(buf, p)
            if not flags & 0x08:
                addr, _q = _uleb(buf, q)
                out.setdefault(prefix, addr)
            p += term
        count = buf[p]
        p += 1
        for _ in range(count):
            end = buf.index(b'\0', p)
            edge = bytes(buf[p:end]).decode('ascii', 'replace')
            child, p = _uleb(buf, end + 1)
            stack.append((child, prefix + edge))
    return out


def parse_cache_image(cache_dir: str | Path, install: str) -> dict:
    """An image found only in a dyld_sim shared cache, shaped like ``parse_macho``'s result.

    Only ``__TEXT`` is carried (``data`` is its bytes, file offset 0 = the header). ``symbols`` are the
    image's own symbol table where the cache kept it (Apple's prebuilt caches do: every static function and
    Objective-C method is named), and its exported names either way. A cache built with its local symbols
    stripped has exports only, and says so (``exports_only``). ``sha256`` is None (a cached image has no file).
    """
    import mmap
    cache_dir = Path(cache_dir)
    names = sorted(n.name for n in cache_dir.iterdir()
                   if n.name == CACHE_BASE or (n.name.startswith(CACHE_BASE + '.') and n.name[len(CACHE_BASE) + 1:].isdigit()))
    if CACHE_BASE not in names:
        raise ScanError('%s: no %s' % (cache_dir, CACHE_BASE))
    maps, views = [], {}
    for n in names:
        with open(cache_dir / n, 'rb') as f:
            m = mmap.mmap(f.fileno(), 0, prot=mmap.PROT_READ)
        if m[:16] != b'dyld_v1   arm64\0':
            raise ScanError('%s: not an arm64 dyld cache' % n)
        views[n] = m
        moff, mcount = struct.unpack_from('<II', m, 16)
        for k in range(mcount):
            addr, size, fileoff = struct.unpack_from('<QQQ', m, moff + 32 * k)
            maps.append((addr, size, fileoff, m))

    def vm(addr: int, n: int) -> bytes:
        for a, size, fileoff, m in maps:
            if a <= addr and addr + n <= a + size:
                return m[fileoff + addr - a:fileoff + addr - a + n]
        raise ScanError('%s: 0x%x+%d is in no cache mapping' % (install, addr, n))

    main = views[CACHE_BASE]
    ioff, icount = struct.unpack_from('<II', main, 0x1c0)
    want = install.encode() + b'\0'
    hits = []
    for k in range(icount):
        addr, _mt, _ino, poff = struct.unpack_from('<QQQI', main, ioff + 32 * k)
        if main[poff:poff + len(want)] == want:
            hits.append(addr)
    if len(hits) != 1:
        raise ScanError('%s is in the cache %d times' % (install, len(hits)))
    hdr = hits[0]
    magic, _ct, _cs, _ft, ncmds, sizeofcmds = struct.unpack('<IiiIII', vm(hdr, 24))
    if magic != MH_MAGIC_64:
        raise ScanError('%s: bad Mach-O magic in the cache' % install)
    cmds = vm(hdr + 32, sizeofcmds)
    uuid, segs, sects, trie, symtab = None, {}, [], None, None
    off = 0
    for _ in range(ncmds):
        cmd, size = struct.unpack_from('<II', cmds, off)
        if cmd == LC_UUID:
            uuid = bytes(cmds[off + 8:off + 24])
        elif cmd == LC_SYMTAB:
            symtab = struct.unpack_from('<IIII', cmds, off + 8)
        elif cmd == LC_SEGMENT_64:
            name = cmds[off + 8:off + 24].split(b'\0', 1)[0].decode()
            vmaddr, vmsize, fileoff, _fs, _mp, _ip, nsects, _fl = struct.unpack_from('<QQQQiiII', cmds, off + 24)
            segs[name] = (vmaddr, vmsize, fileoff)
            for s in range(nsects):
                so = off + 72 + 80 * s
                sname = cmds[so:so + 16].split(b'\0', 1)[0].decode()
                addr, ssize = struct.unpack_from('<QQ', cmds, so + 32)
                sects.append((sname, name, addr, ssize))
        elif cmd == LC_DYLD_EXPORTS_TRIE:
            trie = struct.unpack_from('<II', cmds, off + 8)
        elif cmd == LC_DYLD_INFO_ONLY and trie is None:
            trie = struct.unpack_from('<II', cmds, off + 40)
        off += size
    text = segs.get('__TEXT')
    if not text or text[0] != hdr:
        raise ScanError('%s: __TEXT does not start at the header' % install)
    data = vm(hdr, text[1])
    symbols: dict[str, int] = {}
    le = segs.get('__LINKEDIT')
    if trie and trie[1] and le:
        blob = vm(le[0] + trie[0] - le[2], trie[1])
        symbols = {k: hdr + v for k, v in _export_trie(blob, 0, len(blob)).items()}
    exports = len(symbols)
    if symtab and symtab[1] and le:
        symoff, nsyms, stroff, strsize = symtab
        names, table = vm(le[0] + stroff - le[2], strsize), vm(le[0] + symoff - le[2], 16 * nsyms)
        for name, value in _nlist_symbols(table, names, nsyms):
            symbols.setdefault(name, value)
    return {
        'file': '%s:%s' % (cache_dir, install), 'bytes': len(data), 'sha256': None, 'uuid': uuid,
        'cputype': None, 'cpusubtype': None, 'chained_fixups': None, 'image_base': hdr,
        'segments': [{'name': '__TEXT', 'vmaddr': hdr, 'vmsize': text[1], 'fileoff': 0, 'filesize': text[1]}],
        'sections': [{'name': n, 'segment': sg, 'addr': a, 'size': sz, 'offset': a - hdr}
                     for n, sg, a, sz in sects if sg == '__TEXT'],
        'symbols': symbols, 'data': data, 'cached': True, 'exports_only': len(symbols) == exports,
    }


def _site_words(image: dict, site_vm: int, n: int) -> str | None:
    off = vm_to_file_range(image, site_vm, 4 * n)
    if off is None:
        return None
    return ' '.join('%08x' % w for w in struct.unpack_from('<%dI' % n, image['data'], off))


def _words_text(pat: bytes) -> str:
    return ' '.join('%08x' % w for w in struct.unpack('<%dI' % (len(pat) // 4), pat))


def find_in_function(image: dict, start: int, pat: bytes) -> Iterator[int]:
    """Every aligned address after ``start`` and before the image's next symbol that holds ``pat``."""
    end = min((v for v in image['symbols'].values() if v > start), default=None)
    if end is None:
        return
    f = vm_to_file_range(image, start, end - start)
    if f is None:
        return
    body = image['data'][f:f + end - start]
    at = body.find(pat, 4)
    while at >= 0:
        if at % 4 == 0:
            yield start + at
        at = body.find(pat, at + 1)


def resolve_anchor(anchor: dict, image: dict) -> dict:
    """Locate one anchor's site in ``image`` without its hint.

    Order: the symbol (plus ``symbol_offset`` for an interior site; when the words there differ, the one hit of
    the pattern inside that function), else the one aligned text hit of the pattern, else the pinned identity (the
    image IS the one the anchor was measured on: its LC_UUID or SHA-256 matches and ``verify_anchor`` passes, so the
    hint stands). The site's pin (pattern words or site SHA-256) must hold at the site found, and an interior site
    that has no pin is never carried to another build. Returns ``{'id', 'status': 'resolved' |
    'human', 'how', 'offset', 'uuid', 'detail'}``; ``human`` means a person must find the site.
    """
    out = {'id': anchor.get('id', '?'), 'status': 'human', 'how': None, 'offset': None,
           'uuid': image['uuid'].hex() if image.get('uuid') else None, 'detail': ''}
    base = image['image_base']
    pat = pattern_bytes(anchor)
    interior = anchor.get('site_position', 'entry') == 'interior'
    delta = anchor.get('symbol_offset')
    vm_sym, err = resolve_symbol(image, anchor.get('symbol'), mangled=anchor.get('symbol_mangled'))
    if err:
        out['detail'] = err
        return out
    site, how = None, None
    measured_on = ((anchor.get('uuid') and out['uuid'] == anchor['uuid'])
                   or (anchor.get('image_sha256') and image.get('sha256') == anchor['image_sha256']))
    pinned = pat is not None or anchor.get('pattern_sha256') is not None
    if vm_sym is not None and (not interior or delta is not None):
        site, how = vm_sym + (delta if interior else 0), ('symbol+offset' if interior else 'symbol')
        if interior and not measured_on:
            if not pinned:   # the code before the site may have grown or shrunk: nothing here can tell
                out.update(offset=site - base, how=how, detail='interior site at 0x%x with no pin: another build may have moved it '
                           'inside its function' % (site - base))
                return out
            if pat is not None and _site_words(image, site, len(pat) // 4) != _words_text(pat):
                hits = list(find_in_function(image, vm_sym, pat))
                if len(hits) == 1:
                    site, how = hits[0], 'pattern in function'
    elif pat is not None:
        hits = list(find_all(image, pat))
        if len(hits) == 1:
            site, how = file_to_vm(image, hits[0]), 'pattern'
        elif hits:
            out['detail'] = 'pattern found %d times' % len(hits)
            return out
    if site is None:
        if measured_on and anchor.get('offset_hint') is not None and verify_anchor(anchor, image)['status'] == 'pass':
            site, how = base + anchor['offset_hint'], 'pinned identity'
        else:
            why = []
            if vm_sym is None:
                why.append('symbol %r not in the image%s' % (anchor.get('symbol_mangled') or anchor.get('symbol'),
                                                             ' (exports only: cached image)' if image.get('exports_only') else ''))
            elif interior:
                why.append('interior site has no symbol_offset')
            why.append('pattern not in __text' if pat is not None else 'no pattern to search')
            out['detail'] = '; '.join(why)
            return out
    if pat is not None:
        got = _site_words(image, site, len(pat) // 4)
        if got != anchor.get('pattern_hex') and got != _words_text(pat):
            out.update(offset=site - base, how=how, detail='site found by %s at 0x%x but its words differ: %s'
                       % (how, site - base, got))
            return out
    elif anchor.get('pattern_sha256') is not None:
        n = anchor.get('pattern_bytes') or 0
        f = vm_to_file_range(image, site, n) if n else None
        got = hashlib.sha256(image['data'][f:f + n]).hexdigest() if f is not None else None
        if got != anchor['pattern_sha256']:
            out.update(offset=site - base, how=how, detail='site found by %s at 0x%x but its SHA-256 differs' % (how, site - base))
            return out
    out.update(status='resolved', how=how, offset=site - base,
               detail='0x%x by %s' % (site - base, how))
    return out


def apply_resolved(anchor: dict, r: dict, image: dict) -> dict:
    """The anchor with ``r``'s site and the image's identity written in (a copy)."""
    a = dict(anchor)
    a['offset_hint'] = r['offset']
    a['offset_hint_hex'] = '0x%x' % r['offset']
    if r['how'] == 'pattern in function':
        vm_sym, _err = resolve_symbol(image, a.get('symbol'), mangled=a.get('symbol_mangled'))
        a['symbol_offset'] = image['image_base'] + r['offset'] - vm_sym
        a['symbol_offset_hex'] = '0x%x' % a['symbol_offset']
    if 'uuid' in a or 'c' in a:
        a['uuid'] = r['uuid']
    if 'image_sha256' in a:
        if image.get('sha256'):
            a['image_sha256'] = image['sha256']
        else:   # a cached image has no file to hash: its LC_UUID names it
            a.pop('image_sha256')
            a['uuid'] = r['uuid']
    return a


SITE = ('library', 'uuid', 'offset_hint', 'pattern_hex', 'pattern_sha256')   # what says that a row is about the same place


def rows_to_write(have: list[dict], found: list[dict], order: list[str]) -> list[dict]:
    """A descriptor's rows after a scan: ``have`` are its rows now, ``found`` the resolved ones, ``order`` the ids of the source.

    A new row does not name a C consumer (``c``): with a row the patch behind it acts, and most patches count on more of
    the build than the site, a field's place or a register. A person adds ``c`` once that holds, and a later scan keeps it, as it
    keeps the notes, and the rows of sites that it does not find. A site that the scan now finds somewhere else keeps its notes
    only: what a person saw (``c``, ``verified``) was seen at the old place."""
    rows = {a['id']: a for a in have}
    for a in found:
        old = rows.get(a['id'], {})
        keep = ('note', 'source') + (() if any(old.get(k) != a.get(k) for k in SITE) else ('c', 'verified'))
        own = {k: v for k, v in old.items() if k in keep}
        rows[a['id']] = {**{k: v for k, v in a.items() if k not in ('c', 'note', 'source', 'verified')}, **own}
    return [rows[i] for i in dict.fromkeys([*order, *rows]) if i in rows]


def _open_image(lib: str, images: dict[str, Path], cache_dir: Path | None) -> dict | None:
    if lib in images:
        return parse_macho(images[lib])
    if cache_dir is not None:
        install = lib if lib.startswith('/') else '/System/Library/%s/%s' % (
            'PrivateFrameworks' if lib.startswith('UIKitCore') else 'Frameworks', lib)
        return parse_cache_image(cache_dir, install)
    return None


def cmd_resolve(args) -> int:
    d = _load(args.key, args.descriptor)
    source = _load(args.anchors_from, None) if args.anchors_from else d
    images = _parse_images(args.image)
    cache_dir = Path(args.cache_dir) if args.cache_dir else None
    parsed: dict[str, dict | None] = {}
    results, anchors = [], []
    for a in source.get('patch_anchors') or []:
        lib = a.get('library')
        if lib not in parsed:
            try:
                parsed[lib] = _open_image(lib, images, cache_dir)
            except ScanError as e:
                parsed[lib] = None
                results.append({'id': a['id'], 'status': 'human', 'how': None, 'offset': None, 'uuid': None,
                                'detail': 'image unreadable: %s' % e})
                continue
        img = parsed[lib]
        if img is None:
            results.append({'id': a['id'], 'status': 'human', 'how': None, 'offset': None, 'uuid': None,
                            'detail': 'no image for %r' % lib})
            continue
        r = resolve_anchor(a, img)
        results.append(r)
        if r['status'] == 'resolved':
            anchors.append(apply_resolved(a, r, img))
    if args.json:
        print(json.dumps({'descriptor': d['key'], 'anchors_from': source['key'], 'results': results}, indent=1))
    else:
        for r in results:
            print('%-8s %-46s %s' % (r['status'].upper(), r['id'], r['detail']))
        print('resolve %s (anchors of %s): %d resolved, %d need a human'
              % (d['key'], source['key'], sum(r['status'] == 'resolved' for r in results),
                 sum(r['status'] != 'resolved' for r in results)))
    if args.write:
        path = Path(args.descriptor) if args.descriptor else HERE / ('%s.json' % d['key'])
        doc = json.loads(path.read_text(encoding='utf-8'))
        seen = {a['id'] for a in doc.get('patch_anchors') or [] if a.get('c') or a.get('verified')}
        doc['patch_anchors'] = rows_to_write(doc.get('patch_anchors') or [], anchors, [a['id'] for a in source['patch_anchors']])
        problems = RD.validate_descriptor(doc)
        if problems:
            raise ScanError('resolved descriptor is invalid: %s' % '; '.join(problems[:5]))
        path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
        rows = doc['patch_anchors']
        for a in rows:
            if a['id'] in seen and not (a.get('c') or a.get('verified')):
                print('MOVED    %s: another place than before, so its patch is off in the C until a person has looked again' % a['id'])
        print('wrote %s: %d anchors, %d of them used by the C' % (path, len(rows), sum(bool(a.get('c')) for a in rows)))
    return 0 if all(r['status'] == 'resolved' for r in results) else 1


# ---------------------------------------------------------------------------------------------
# emit-c: the GENERATED anchor tables in the C that consumes them

GEN_BEGIN = '/* BEGIN GENERATED runtime anchors (canon/stack/runtimes/runtime_anchor_scan.py emit-c): do not edit, rescan. */'
GEN_END = '/* END GENERATED runtime anchors */'
C_MAX_WORDS = 8
_C_PRELUDE = r'''#ifndef FL_ANCHOR_ROW_DEFINED
#define FL_ANCHOR_ROW_DEFINED 1
#include <stdint.h>
#include <string.h>
/* One runtime's site of a patch anchor: the image's LC_UUID, the site's offset from the image header, and what the
 * code must find at the site before it touches it (nwords instruction words, or the SHA-256 of sha_bytes bytes). */
typedef struct fl_anchor_row {
    const char *runtime;
    uint8_t uuid[16];
    uint32_t offset, nwords, words[8], sha_bytes;
    uint8_t sha256[32];
} fl_anchor_row;
/* The LC_UUID of a loaded 64-bit Mach-O image (file or shared cache), or NULL. */
static inline __attribute__((unused)) const uint8_t *fl_anchor_image_uuid(const void *header) {
    uint32_t h[6];
    if (!header) return 0;
    memcpy(h, header, sizeof h);
    if (h[0] != 0xfeedfacfu) return 0;
    const uint8_t *lc = (const uint8_t *)header + 32, *end = lc + h[5];
    for (uint32_t i = 0; i < h[4] && lc + 8 <= end; i++) {
        uint32_t c[2];
        memcpy(c, lc, sizeof c);
        if (c[1] < 8 || lc + c[1] > end) return 0;
        if (c[0] == 0x1b && c[1] >= 24) return lc + 8;
        lc += c[1];
    }
    return 0;
}
/* The row for the image at header (matched by its LC_UUID), or NULL: no row means this runtime has no measured site. */
static inline __attribute__((unused)) const fl_anchor_row *fl_anchor_find(const fl_anchor_row *rows, unsigned n, const void *header) {
    const uint8_t *u = fl_anchor_image_uuid(header);
    for (unsigned i = 0; u && i < n; i++)
        if (!memcmp(rows[i].uuid, u, 16)) return &rows[i];
    return 0;
}
#define FL_ANCHOR(name, header) fl_anchor_find(fl_anchor_##name, (unsigned)(sizeof(fl_anchor_##name) / sizeof(fl_anchor_##name[0])), (header))
#endif'''


def _c_row(key: str, a: dict) -> str:
    words = [int(w, 16) for w in a['pattern_hex'].split()] if a.get('pattern_hex') else []
    if len(words) > C_MAX_WORDS:
        raise ScanError('%s: %d pattern words (the C row holds %d)' % (a['id'], len(words), C_MAX_WORDS))
    sha = bytes.fromhex(a['pattern_sha256']) if a.get('pattern_sha256') else b''
    uuid = bytes.fromhex(a['uuid'])
    return '    {"%s", {%s}, 0x%x, %d, {%s}, %d, {%s}},' % (
        key, ','.join('0x%02x' % b for b in uuid), a['offset_hint'], len(words),
        ','.join('0x%08x' % w for w in words) or '0', a.get('pattern_bytes') or 0 if sha else 0,
        ','.join('0x%02x' % b for b in sha) or '0')


def c_blocks(descriptors: list[dict]) -> dict[str, str]:
    """``{repo-relative file: GENERATED block}`` for every anchor that names a C consumer (``c``)."""
    specs: dict[str, dict] = {}
    rows: dict[str, list[str]] = {}
    consts: dict[str, list[str]] = {}
    for d in sorted(descriptors, key=lambda d: d['key']):
        for a in d.get('patch_anchors') or []:
            c = a.get('c')
            if not c:
                continue
            prev = specs.setdefault(a['id'], {'c': c, 'anchor': a})
            if prev['c'] != c:
                raise ScanError('%s: C consumer differs between descriptors (%r vs %r)' % (a['id'], prev['c'], c))
            if not a.get('uuid') or a.get('offset_hint') is None:
                raise ScanError('%s in %s: a C anchor needs uuid and offset_hint' % (a['id'], d['key']))
            rows.setdefault(a['id'], []).append(_c_row(d['key'], a))
            if c.get('const'):
                consts.setdefault(a['id'], []).append('enum { fl_anchor_%s_%s = 0x%x };   /* compile-time only: the dh cache pin declaration asserts against it */'
                                                      % (c['name'], d['runtime']['build'], a['offset_hint']))
    names: dict[str, str] = {}
    files: dict[str, list[str]] = {}
    for aid, s in sorted(specs.items(), key=lambda kv: (kv[1]['c']['file'], kv[1]['c']['name'])):
        c, a = s['c'], s['anchor']
        if not _CPP_IDENT_RE.match(c['name']) or c['name'] in names:
            raise ScanError('%s: C name %r is not a unique identifier' % (aid, c['name']))
        names[c['name']] = aid
        what = a.get('symbol') + (' +%s' % a['symbol_offset_hex'] if a.get('symbol_offset_hex') else '')
        part = ['/* %s: %s in %s */' % (aid, what, a['library'])]
        part += consts.get(aid, [])
        part += ['static const fl_anchor_row fl_anchor_%s[] __attribute__((unused)) = {' % c['name']] + rows[aid] + ['};']
        files.setdefault(c['file'], []).append('\n'.join(part))
    return {f: '\n'.join([GEN_BEGIN, _C_PRELUDE] + parts + [GEN_END]) for f, parts in files.items()}


def replace_block(text: str, block: str, where: str) -> str:
    if text.count(GEN_BEGIN) != 1 or text.count(GEN_END) != 1:
        raise ScanError('%s: expected one GENERATED runtime anchors block' % where)
    head, rest = text.split(GEN_BEGIN, 1)
    _old, tail = rest.split(GEN_END, 1)
    return head + block + tail


def emit_c_drift(descriptors: list[dict], repo: Path = REPO) -> list[str]:
    """Problems between the descriptors and the GENERATED blocks in the tree (empty = in sync)."""
    problems = []
    blocks = c_blocks(descriptors)
    for rel, block in sorted(blocks.items()):
        p = repo / rel
        if not p.is_file():
            problems.append('%s: missing (a C anchor names it)' % rel)
            continue
        text = p.read_text(encoding='utf-8')
        try:
            if replace_block(text, block, rel) != text:
                problems.append('%s: GENERATED block differs from the descriptors (run emit-c --write)' % rel)
        except ScanError as e:
            problems.append(str(e))
    for root in ('runtime', 'canon/stack'):
        for p in sorted((repo / root).rglob('*')):
            if p.suffix in ('.c', '.m', '.h', '.mm') and p.is_file():
                rel = p.relative_to(repo).as_posix()
                if rel not in blocks and GEN_BEGIN in p.read_text(encoding='utf-8', errors='replace'):
                    problems.append('%s: GENERATED block that no anchor names' % rel)
    return problems


def _catalog_descriptors() -> list[dict]:
    try:
        return list(RD.catalog()['docs'].values())
    except RD.DescriptorError as e:
        raise ScanError(str(e)) from e


def cmd_emit_c(args) -> int:
    repo = Path(args.repo) if args.repo else REPO
    descriptors = _catalog_descriptors()
    if args.check:
        problems = emit_c_drift(descriptors, repo)
        for p in problems:
            print('DRIFT    %s' % p)
        print('emit-c: %d files, %d problems' % (len(c_blocks(descriptors)), len(problems)))
        return 1 if problems else 0
    blocks = c_blocks(descriptors)
    for rel, block in sorted(blocks.items()):
        p = repo / rel
        text = p.read_text(encoding='utf-8')
        new = replace_block(text, block, rel)
        if args.write:
            if new != text:
                p.write_text(new, encoding='utf-8')
                print('wrote %s' % rel)
        else:
            print('// %s\n%s' % (rel, block))
    return 0


# ---------------------------------------------------------------------------------------------
# Drift audit


def _digest(lines: list[str]) -> str:
    body = '\n'.join(sorted(set(lines))).encode('utf-8')
    return hashlib.sha256(body).hexdigest()


def _scan_file(path: Path, version_rx: list[re.Pattern], offset_rx: re.Pattern) -> dict:
    version_lines, offset_lines = [], []
    try:
        text = path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return {}
    generated = False
    for raw in text.splitlines():
        line = raw.strip()
        if line == GEN_BEGIN or line == GEN_END:   # emit-c blocks are descriptor data, held in sync by emit-c --check
            generated = line == GEN_BEGIN
            continue
        if not line or generated:
            continue
        if any(rx.search(line) for rx in version_rx):
            version_lines.append(line)
        if offset_rx.search(line):
            offset_lines.append(line)
    out = {}
    if version_lines:
        out['version'] = {'count': len(version_lines), 'digest': _digest(version_lines)}
    if offset_lines:
        out['offset'] = {'count': len(offset_lines), 'digest': _digest(offset_lines)}
    return out


def _ignored(rel: str, globs: list[str]) -> bool:
    for g in globs:
        if g.endswith('/'):
            if rel.startswith(g):
                return True
        elif '*' in g:
            if fnmatch.fnmatch(rel, g):
                return True
        elif rel == g:
            return True
    return False


def scan_tree(descriptor: dict, repo: Path = REPO) -> dict:
    """Scan the descriptor's audit roots. Returns ``{relpath: {class: {count, digest}}}``."""
    audit = descriptor.get('audit') or {}
    roots = audit.get('roots') or ['canon/stack', 'runtime']
    exts = set(audit.get('code_extensions') or ['.py', '.m', '.c', '.h', '.mm', '.sh', '.S'])
    globs = list(audit.get('ignore_globs') or [])
    version_rx = [re.compile(r'(?<![\w.])(?:' + rx + r')(?![\w.])') for rx in (audit.get('version_patterns') or [])]
    offset_rx = re.compile(audit.get('offset_pattern') or r'0x[0-9a-fA-F]{5,}')
    if not version_rx:
        raise ScanError('descriptor audit has no version_patterns')
    entries: dict[str, dict] = {}
    for root in roots:
        base = repo / root
        if not base.exists():
            continue
        for p in sorted(base.rglob('*')):
            if not p.is_file() or p.suffix not in exts:
                continue
            rel = p.relative_to(repo).as_posix()
            if _ignored(rel, globs):
                continue
            hit = _scan_file(p, version_rx, offset_rx)
            if hit:
                entries[rel] = hit
    return entries


def baseline_document(entries: dict, descriptor: dict) -> dict:
    audit = descriptor.get('audit') or {}
    return {
        'kind': BASELINE_KIND,
        'schema_version': 1,
        'descriptor': descriptor['key'],
        'roots': list(audit.get('roots') or []),
        'note': 'Generated by runtime_anchor_scan.py --write. Repo-relative paths and line digests only.',
        'entries': entries,
    }


def load_baseline(path: Path) -> dict:
    try:
        doc = json.loads(path.read_text(encoding='utf-8'))
    except OSError as e:
        raise ScanError('cannot read baseline %s: %s' % (path, e)) from e
    except ValueError as e:
        raise ScanError('baseline %s is not JSON: %s' % (path, e)) from e
    if doc.get('kind') != BASELINE_KIND:
        raise ScanError('baseline %s: wrong kind %r' % (path, doc.get('kind')))
    if not isinstance(doc.get('entries'), dict):
        raise ScanError('baseline %s: no entries object' % path)
    return doc


def diff_baseline(baseline: dict, current: dict) -> dict:
    base = baseline['entries']
    new_files, changed, stale, clean = [], [], [], []
    for rel in sorted(set(base) | set(current)):
        b, c = base.get(rel), current.get(rel)
        if b is None:
            new_files.append({'file': rel, 'classes': sorted(c)})
        elif c is None:
            stale.append(rel)
        elif b != c:
            changed.append({'file': rel, 'baseline': b, 'current': c})
        else:
            clean.append(rel)
    return {'new': new_files, 'changed': changed, 'stale': stale, 'clean': clean}


# ---------------------------------------------------------------------------------------------
# CLI


def _parse_images(values: list[str] | None) -> dict[str, Path]:
    out = {}
    for v in values or []:
        lib, sep, path = v.partition('=')
        if not sep or not lib or not path:
            raise ScanError('--image expects LIB=PATH, got %r' % v)
        out[lib] = Path(path)
    return out


def _load(key: str | None, path: str | None) -> dict:
    try:
        return RD.load_descriptor(key, path)
    except RD.DescriptorError as e:
        raise ScanError(str(e)) from e


def cmd_verify(args) -> int:
    d = _load(args.key, args.descriptor)
    repo = Path(args.repo) if args.repo else REPO
    anchors = d.get('patch_anchors') or []
    findings = []
    images = _parse_images(args.image)
    for a in anchors:
        if args.check_sources and (problem := check_sources(a, repo)):
            findings.append(problem)
            continue
        lib = a.get('library')
        img = images.get(lib)
        if img is None:
            findings.append(_finding(a, 'unverified', 'no image for %r' % lib))
            continue
        if not img.is_file():
            findings.append(_finding(a, 'fail', 'image missing: %s' % img))
            continue
        try:
            parsed = parse_macho(img)
        except ScanError as e:
            findings.append(_finding(a, 'fail', str(e)))
            continue
        findings.append(verify_anchor(a, parsed))
    fails = [f for f in findings if f['status'] == 'fail']
    unverified = [f for f in findings if f['status'] == 'unverified']
    passed = [f for f in findings if f['status'] == 'pass']
    if args.json:
        print(json.dumps({'descriptor': d['key'], 'anchors': len(anchors),
                          'pass': len(passed), 'fail': len(fails), 'unverified': len(unverified),
                          'findings': findings}, indent=1))
    else:
        for f in findings:
            if f['status'] != 'pass':
                print('%-9s %-42s %s' % (f['status'].upper(), f['id'], f['detail']))
        print('verify %s: %d anchors, %d pass, %d fail, %d unverified'
              % (d['key'], len(anchors), len(passed), len(fails), len(unverified)))
    if fails or (args.require_verified and (unverified or not anchors)):
        return 1
    return 0


def cmd_audit(args) -> int:
    d = _load(args.key, args.descriptor)
    baseline_path = Path(args.baseline) if args.baseline else HERE / BASELINE_NAME
    current = scan_tree(d, Path(args.repo) if args.repo else REPO)
    if args.write:
        doc = baseline_document(current, d)
        baseline_path.write_text(json.dumps(doc, indent=1, sort_keys=True) + '\n', encoding='utf-8')
        print('wrote %s: %d files, %d entries'
              % (baseline_path, len(current), sum(len(v) for v in current.values())))
        return 0
    if not baseline_path.is_file():
        raise ScanError('no baseline at %s (run --write first)' % baseline_path)
    baseline = load_baseline(baseline_path)
    if baseline.get('descriptor') != d['key']:
        print('audit: baseline is for %r, descriptor is %r' % (baseline.get('descriptor'), d['key']))
        return 1
    r = diff_baseline(baseline, current)
    if args.json:
        print(json.dumps({'descriptor': d['key'], **r}, indent=1))
    else:
        for item in r['new']:
            print('NEW      %s (%s)' % (item['file'], ', '.join(item['classes'])))
        for item in r['changed']:
            print('CHANGED  %s' % item['file'])
        for rel in r['stale']:
            print('STALE    %s' % rel)
        print('audit %s: %d clean, %d new, %d changed, %d stale'
              % (d['key'], len(r['clean']), len(r['new']), len(r['changed']), len(r['stale'])))
    if r['new'] or r['changed']:
        return 1
    if args.strict_stale and r['stale']:
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description='Verify runtime patch anchors and audit version drift.')
    sub = ap.add_subparsers(dest='cmd', required=True)
    v = sub.add_parser('verify', help='validate the descriptor and resolve anchors')
    v.add_argument('--key', default=RD.DEFAULT_KEY)
    v.add_argument('--descriptor')
    v.add_argument('--image', action='append', metavar='LIB=PATH',
                   help='Mach-O image for a library (repeatable)')
    v.add_argument('--check-sources', dest='check_sources', action='store_true', default=True)
    v.add_argument('--no-check-sources', dest='check_sources', action='store_false')
    v.add_argument('--repo', help='repository root for --check-sources (default: this checkout)')
    v.add_argument('--require-verified', action='store_true', help='fail if any anchor lacks binary verification')
    v.add_argument('--json', action='store_true')
    v.set_defaults(func=cmd_verify)
    a = sub.add_parser('audit', help='compare hard-coded versions/offsets against the baseline')
    a.add_argument('--key', default=RD.DEFAULT_KEY)
    a.add_argument('--descriptor')
    a.add_argument('--baseline')
    a.add_argument('--write', action='store_true', help='rewrite the baseline from the current tree')
    a.add_argument('--strict-stale', action='store_true', help='stale entries are a failure')
    a.add_argument('--repo', help='repository root to scan (default: this checkout)')
    a.add_argument('--json', action='store_true')
    a.set_defaults(func=cmd_audit)
    r = sub.add_parser('resolve', help="find each anchor's site in an image by symbol or pattern (not its hint)")
    r.add_argument('--key', default=RD.DEFAULT_KEY, help='the descriptor to report on (and --write)')
    r.add_argument('--descriptor')
    r.add_argument('--anchors-from', help='take the anchors from this descriptor key (a new runtime starts from the default)')
    r.add_argument('--image', action='append', metavar='LIB=PATH', help='Mach-O image for a library (repeatable)')
    r.add_argument('--cache-dir', help='a dyld_sim shared cache directory for libraries with no --image')
    r.add_argument('--write', action='store_true', help="write the resolved anchors into the descriptor's patch_anchors")
    r.add_argument('--json', action='store_true')
    r.set_defaults(func=cmd_resolve)
    e = sub.add_parser('emit-c', help='write (or --check) the GENERATED anchor tables in the C that uses them')
    e.add_argument('--write', action='store_true', help='rewrite the GENERATED blocks in place')
    e.add_argument('--check', action='store_true', help='exit 1 when a GENERATED block and the descriptors disagree')
    e.add_argument('--repo', help='repository root (default: this checkout)')
    e.set_defaults(func=cmd_emit_c)
    args = ap.parse_args(argv)
    try:
        return args.func(args)
    except ScanError as e:
        print('runtime_anchor_scan: %s' % e, file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())