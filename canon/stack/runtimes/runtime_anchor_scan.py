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
        for i in range(nsyms):
            if symoff + 16 * (i + 1) > len(data):
                break
            n_strx, n_type, n_sect, n_desc, n_value = struct.unpack_from('<IBBHQ', data, symoff + 16 * i)
            if n_strx == 0 or n_strx >= strsize or stroff + n_strx >= len(data):
                continue
            start = stroff + n_strx
            end = data.find(b'\0', start, stroff + strsize)
            if end < 0:
                continue
            name = data[start:end].decode('ascii', 'replace')
            if name and (n_type & 0x0e) in (0x02, 0x0e):    # N_ABS / N_SECT
                symbols.setdefault(name, n_value)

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
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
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
    args = ap.parse_args(argv)
    try:
        return args.func(args)
    except ScanError as e:
        print('runtime_anchor_scan: %s' % e, file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())