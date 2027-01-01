"""lab 2 t176 + fix-1215: runtime/ui-runtime-inputs/dh_cache_pins.py, the runner's self-check before DisplayHost may map the
shared cache.

A synthetic image and a synthetic dyld cache (no Apple bytes): the cache copy keeps __TEXT at the header and every section at
its in-segment offset, moves __DATA_CONST, stores its pointers in slide-info v5 form, leaves zero slack after __TEXT, and
rewrites a code window the way the cache builder does (ADRP to another page, a GOT LDR made an ADD to the loaded pointer).
A synthetic DisplayHost source tree declares what the build needs (DH_CACHE_*). The check passes on it; each planted mismatch
refuses with its reason, so the runner keeps DisplayHost uncached:
  - fix-1215 P1 "incomplete table": the table must list exactly the declared set (a dropped or extra row, an empty code list,
    a source helper without its declaration), be the view build's own table and schema, and pin every image's identity;
  - fix-1215 P1 "rewrite masks": the same opcode and registers with another immediate, an immediate without its ADRP, SUB, a
    GOT load made the address of another target;
  - fix-1215 P1 "island writes": a segment of another image over the slack, a read-only mapping, a host out of branch reach;
  - fix-1215 P2: run.py's wiring, executed: pass, refusal, checker exception, no admission, explicit off.
The real 23F77 table is checked against the C sources (the declared set, and the literal words where the source spells them)."""
import ast
import copy
import hashlib
import importlib.util
import json
import os
import plistlib
import re
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / 'runtime/ui-runtime-inputs'))
import dh_cache_pins as pins   # noqa: E402

INSTALL = '/System/Library/Frameworks/Fake.framework/Fake'
FAR = '/usr/lib/system/libfar.dylib'
CBASE = 0x180000000
TEXT_AT = CBASE + 0x4000          # the image's header in the cache
DC_AT = CBASE + 0x20000           # its __DATA_CONST in the cache (moved: on disk text+0x4000)
FAR_AT = CBASE + 0x8000000        # a second image 128 MiB away (its own R-X mapping)
UUID = bytes(range(16))
FAR_UUID = bytes(range(16, 32))
BUILD = 'FAKE1'


def seg(name, vmaddr, vmsize, fileoff, filesize, sects=()):
    body = struct.pack('<16sQQQQiiII', name.encode(), vmaddr, vmsize, fileoff, filesize, 7, 5, len(sects), 0)
    for sn, addr, size, off in sects:
        body += struct.pack('<16s16sQQIIIIIIII', sn.encode(), name.encode(), addr, size, off, 4, 0, 0, 0, 0, 0, 0)
    return struct.pack('<II', 0x19, 8 + len(body)) + body


def header(text, dc, le, flags=0, uuid=UUID, text_size=0x4000, sect_shift=0):
    cmds = [seg('__TEXT', text, text_size, 0, 0x4000, [('__text', text + 0x1000 + sect_shift, 0x2000, 0x1000)]),
            seg('__DATA_CONST', dc, 0x4000, 0x4000, 0x4000, [('__const', dc, 0x100, 0x4000)]),
            seg('__LINKEDIT', le, 0x1000, 0x8000, 0x1000),
            struct.pack('<II16s', 0x1b, 24, uuid)]
    blob = b''.join(cmds)
    return struct.pack('<IiiIIIII', 0xfeedfacf, 0x0100000c, 0, 6, len(cmds), len(blob), flags, 0) + blob


def far_header(text, flags=0, extra=()):
    cmds = [seg('__TEXT', text, 0xf00, 0, 0xf00, [('__text', text + 0x100, 0x100, 0x100)])] + list(extra) + \
           [struct.pack('<II16s', 0x1b, 24, FAR_UUID)]
    blob = b''.join(cmds)
    return struct.pack('<IiiIIIII', 0xfeedfacf, 0x0100000c, 0, 6, len(cmds), len(blob), flags, 0) + blob


def adrp(rd, pages):
    v = pages & 0x1fffff
    return 0x90000000 | ((v & 3) << 29) | ((v >> 2) << 5) | rd


# the code window at disk +0x1200: adrp x8 / ldr x1,[x8,#0x20]; adrp x9 / ldr x2,[x9,#0x28] (a GOT slot); adrp x10 /
# add x10,x10,#0x40; ret; nop. In the cache: adrp x8 and x10 to the moved __DATA_CONST page, and the GOT load made
# adrp x9 + add x2,x9,#0x400 (the slot's pointer, text+0x1400).
DISK_CODE = [adrp(8, 3), 0xf9401101, adrp(9, 3), 0xf9401522, adrp(10, 3), 0x9101014a, 0xd65f03c0, 0xd503201f]
LIVE_CODE = [adrp(8, (DC_AT - (TEXT_AT + 0x1000)) >> 12), 0xf9401101, adrp(9, 0), 0x91100122,
             adrp(10, (DC_AT - (TEXT_AT + 0x1000)) >> 12), 0x9101014a, 0xd65f03c0, 0xd503201f]

SOURCE = '''/* synthetic DisplayHost source */
DH_CACHE_TEXT("pin.text", "%(i)s", 0x1100, 0x1100, 8);
DH_CACHE_POINTERS("pin.table", "%(i)s", 0x4010, 0x4010, "0=0x1200,1=0");
DH_CACHE_SCAN("pin.vtable", "%(i)s", 0x4000, 0x4000, 0x4100, 0x1300, 1);
DH_CACHE_ISLAND("isl.a", "%(i)s", 0x1100, 16, 0x1100);
DH_CACHE_ISLAND("isl.b", "%(i)s", 0x1100, 32, 0x1100);   /* two hooks */
DH_CACHE_CODE("code.w", "%(i)s", 0x1200, 0x1200, 32);
static void *f(void) { return dh_island(0, 0, 0, 0, 0, 0, 0, 0, 0); }
''' % {'i': INSTALL}


def disk_image():
    b = bytearray(0x9000)
    h = header(0, 0x4000, 0x8000)
    b[:len(h)] = h
    struct.pack_into('<II', b, 0x1100, 0xd10083ff, 0x34000f21)    # the pinned words
    struct.pack_into('<8I', b, 0x1200, *DISK_CODE)                # the compared code window
    struct.pack_into('<Q', b, 0x4010, 0x1200)                     # a pointer to text+0x1200 (unslid on disk)
    struct.pack_into('<Q', b, 0x4028, 0x1400)                     # a GOT slot: text+0x1400
    struct.pack_into('<Q', b, 0x4080, 0x1300)                     # a vtable slot to text+0x1300
    return bytes(b)


def build(tmp, mutate=None):
    """the cache dir, view root, source root and table dir; mutate(parts) may plant a mismatch before the files are written"""
    disk = disk_image()
    far_disk = bytearray(0x1000)
    fh = far_header(0)
    far_disk[:len(fh)] = fh
    parts = {'disk': bytearray(disk), 'far_disk': far_disk, 'cache': bytearray(0x16000), 'slide_version': 5, 'cheader': None,
             'far_cheader': far_header(FAR_AT, flags=0x80000000), 'text_prot': (5, 5), 'source': SOURCE, 'extra_source': {},
             'build': BUILD, 'table_name': BUILD, 'live_code': list(LIVE_CODE), 'neighbour': None}
    parts['cheader'] = header(TEXT_AT, DC_AT, CBASE + 0x30000, flags=0x80000000, text_size=0x3f00)
    table = {'schema': pins.SCHEMA, 'runtime': BUILD,
             'images': {'Img': {'install': INSTALL, 'sha256': None, 'uuid': UUID.hex()},
                        'Far': {'install': FAR, 'sha256': None, 'uuid': FAR_UUID.hex()}},
             'sites': [{'id': 'pin.text', 'kind': 'text', 'image': 'Img', 'offset': '0x1100', 'bytes': disk[0x1100:0x1108].hex()},
                       {'id': 'pin.table', 'kind': 'pointer', 'image': 'Img', 'offset': '0x4010',
                        'slots': [{'index': 0, 'target': '0x1200'}, {'index': 1, 'target': None}]},
                       {'id': 'pin.vtable', 'kind': 'pointer-scan', 'image': 'Img', 'offset': '0x4000', 'end': '0x4100', 'target': '0x1300'}],
             'code': [{'id': 'code.w', 'image': 'Img', 'offset': '0x1200', 'length': 32}],
             'islands': [{'id': 'img', 'image': 'Img', 'sites': ['0x1100'], 'sizes': [16, 32], 'hosts': ['Img']}]}
    parts['table'] = table
    if mutate:
        mutate(parts)
    c = parts['cache']
    c[:16] = b'dyld_v1   arm64\0'
    tp = parts['text_prot']
    maps = [(CBASE, 0x10000, 0, tp[0], tp[1]), (DC_AT, 0x4000, 0x10000, 3, 3), (CBASE + 0x30000, 0x1000, 0x14000, 1, 1),
            (FAR_AT, 0x1000, 0x15000, 5, 5)]
    struct.pack_into('<II', c, 0x10, 0x200, len(maps))
    for k, (a, s, fo, mp, ip) in enumerate(maps):
        struct.pack_into('<QQQII', c, 0x200 + 32 * k, a, s, fo, mp, ip)
    struct.pack_into('<II', c, 0x138, 0x300, 1)
    struct.pack_into('<QQQQQQII', c, 0x300, DC_AT, 0x4000, 0x10000, 0x600, 0x40, 0, 3, 3)
    struct.pack_into('<IIIIQ', c, 0x600, parts['slide_version'], 0x4000, 0, 0, CBASE)
    images = [(TEXT_AT, INSTALL), (FAR_AT, FAR)] + ([(CBASE + 0x9000, '/usr/lib/libneighbour.dylib')] if parts['neighbour'] else [])
    struct.pack_into('<II', c, 0x1c0, 0x400, len(images))
    po = 0x500
    for k, (a, path) in enumerate(images):
        struct.pack_into('<QQQI', c, 0x400 + 32 * k, a, 0, 0, po)
        c[po:po + len(path) + 1] = path.encode() + b'\0'
        po += 0x40
    d = parts['disk']
    c[0x4000:0x4000 + 0x3f00] = d[0:0x3f00]                         # __TEXT, trimmed to 0x3f00: 0x100 zero slack follows
    ch = parts['cheader']
    c[0x4000:0x4000 + len(ch)] = ch
    struct.pack_into('<8I', c, 0x4000 + 0x1200, *parts['live_code'])
    c[0x10000:0x14000] = d[0x4000:0x8000]                           # __DATA_CONST
    for off in (0x10, 0x28, 0x80):                                  # pointers in slide-info v5 form: runtimeOffset from CBASE
        target = struct.unpack_from('<Q', d, 0x4000 + off)[0]
        struct.pack_into('<Q', c, 0x10000 + off, TEXT_AT + target - CBASE)
    c[0x15000:0x15000 + 0xf00] = parts['far_disk'][:0xf00]
    c[0x15000:0x15000 + len(parts['far_cheader'])] = parts['far_cheader']
    if parts['neighbour']:
        nh = parts['neighbour']
        c[0x9000:0x9000 + len(nh)] = nh
    if 'after' in parts:
        parts['after'](c)
    root = Path(tmp)
    for path, data in ((INSTALL, d), (FAR, parts['far_disk'])):
        (root / 'view' / Path(path).parent.relative_to('/')).mkdir(parents=True, exist_ok=True)
        (root / 'view' / path.lstrip('/')).write_bytes(bytes(data))
    if parts['build'] is not None:
        (root / 'view' / pins.VERSION_PLIST).parent.mkdir(parents=True, exist_ok=True)
        (root / 'view' / pins.VERSION_PLIST).write_bytes(plistlib.dumps({'ProductBuildVersion': parts['build']}))
    (root / 'cache').mkdir()
    (root / 'cache' / pins.CACHE_BASE).write_bytes(bytes(c))
    for d_ in pins.DISPLAYHOST_SOURCES:
        (root / 'src' / d_).mkdir(parents=True)
    (root / 'src/arm-genuine-ca/fake.h').write_text(parts['source'])
    for rel, text in parts['extra_source'].items():
        (root / 'src' / rel).write_text(text)
    (root / 'tables').mkdir()
    t = parts['table']
    if t['images'].get('Img', {}).get('sha256', 0) is None:
        t['images']['Img']['sha256'] = hashlib.sha256(bytes(d)).hexdigest()
    if t['images'].get('Far', {}).get('sha256', 0) is None:
        t['images']['Far']['sha256'] = hashlib.sha256(bytes(parts['far_disk'])).hexdigest()
    (root / 'tables' / (parts['table_name'] + '.json')).write_text(json.dumps(t))
    return root / 'cache', root / 'view', root / 'src', root / 'tables'


class SelfCheck(unittest.TestCase):
    def run_check(self, mutate=None):
        with tempfile.TemporaryDirectory() as tmp:
            return pins.check(*build(tmp, mutate))

    def refused(self, mutate, reason):
        v = self.run_check(mutate)
        self.assertFalse(v['ok'], v)
        self.assertIn(reason, v['reason'])
        return v

    def test_a_faithful_cache_passes_and_names_the_reservation(self):
        v = self.run_check()
        self.assertTrue(v['ok'], v)
        self.assertEqual((v['sites'], v['code']), (3, 1))
        self.assertEqual(v['table'], BUILD + '.json')
        self.assertEqual(v['images']['Img']['segments']['__DATA_CONST'], hex(DC_AT - TEXT_AT))
        self.assertEqual(v['islands']['img'], {'host': 'Img', 'at': hex(TEXT_AT + 0x3f00), 'free': 0x100, 'need': 48})
        self.assertEqual(v['reservations'], [{'site': INSTALL, 'host': INSTALL, 'rel': 0x3f00, 'len': 0x100}])
        self.assertEqual(pins.islands_env(v), '%s>%s@0x3f00+0x100' % (INSTALL, INSTALL))

    def test_translation_is_identity_for_text_and_moves_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir, view, _s, _t = build(tmp)
            cache = pins.Cache(cache_dir)
            _addr, segs, _d = pins.layout(cache, INSTALL, (view / INSTALL.lstrip('/')).read_bytes())
            self.assertEqual(pins.translate(segs, 0x1100, 8), 0x1100)
            self.assertEqual(pins.translate(segs, 0x4010, 8), DC_AT - TEXT_AT + 0x10)
            with self.assertRaises(pins.Refuse):
                pins.translate(segs, 0x3f80, 0x100)     # past the cache's trimmed __TEXT
            with self.assertRaises(pins.Refuse):
                pins.translate(segs, 0x20000, 4)        # in no segment

    # ---- pins on the cache (lab 2 t176) ----
    def test_a_flipped_pinned_byte_in_the_cache_refuses(self):
        self.refused(lambda p: p.__setitem__('after', lambda c: c.__setitem__(0x4000 + 0x1101, 0x55)), 'pin.text: cache bytes')

    def test_table_bytes_that_are_not_the_disk_bytes_refuse(self):
        def m(p):
            p['table']['sites'][0]['bytes'] = '00' * 8
        self.refused(m, 'on-disk bytes')

    def test_a_moved_section_refuses(self):
        def m(p):
            p['cheader'] = header(TEXT_AT, DC_AT, CBASE + 0x30000, flags=0x80000000, text_size=0x3f00, sect_shift=0x10)
        self.refused(m, 'section __TEXT,__text moved or resized')

    def test_another_uuid_in_the_cache_refuses(self):
        def m(p):
            p['cheader'] = header(TEXT_AT, DC_AT, CBASE + 0x30000, flags=0x80000000, text_size=0x3f00, uuid=b'\x99' * 16)
        self.refused(m, 'LC_UUID differs')

    def test_a_header_not_marked_in_cache_refuses(self):
        def m(p):
            p['cheader'] = header(TEXT_AT, DC_AT, CBASE + 0x30000, flags=0, text_size=0x3f00)
        self.refused(m, 'MH_DYLIB_IN_CACHE')

    def test_a_pointer_to_another_target_refuses(self):
        self.refused(lambda p: p.__setitem__('after', lambda c: struct.pack_into('<Q', c, 0x10010, TEXT_AT + 0x1204 - CBASE)),
                     'pin.table: slot 0')

    def test_a_null_slot_that_is_not_null_refuses(self):
        self.refused(lambda p: p.__setitem__('after', lambda c: struct.pack_into('<Q', c, 0x10018, TEXT_AT + 0x1000 - CBASE)),
                     'pin.table: slot 1')

    def test_a_vtable_without_its_target_refuses(self):
        self.refused(lambda p: p.__setitem__('after', lambda c: struct.pack_into('<Q', c, 0x10080, 0)), 'pin.vtable: 0 slots')

    def test_an_unknown_slide_format_refuses(self):
        self.refused(lambda p: p.__setitem__('slide_version', 9), 'slide info version 9')

    def test_a_missing_cache_file_refuses_without_raising(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir, view, src, tables = build(tmp)
            (cache_dir / pins.CACHE_BASE).unlink()
            v = pins.check(cache_dir, view, src, tables)
        self.assertFalse(v['ok'])
        self.assertIn('no %s' % pins.CACHE_BASE, v['reason'])

    # ---- fix-1215 P1: the table must be complete, for this build, with every identity ----
    def test_a_dropped_text_row_refuses(self):
        self.refused(lambda p: p['table']['sites'].pop(0), 'lacks text pin(s) the DisplayHost build needs: pin.text')

    def test_an_extra_row_the_build_does_not_declare_refuses(self):
        def m(p):
            p['table']['sites'].append({'id': 'pin.extra', 'kind': 'text', 'image': 'Img', 'offset': '0x1108', 'bytes': '00' * 4})
        self.refused(m, 'does not declare: pin.extra')

    def test_an_empty_code_inventory_refuses(self):
        self.refused(lambda p: p['table'].__setitem__('code', []), 'empty code')

    def test_a_code_window_the_build_declares_but_the_table_omits_refuses(self):
        def m(p):
            p['extra_source'] = {'arm-hid-delivery/more.m': 'DH_CACHE_CODE("code.more", "%s", 0x1220, 0x1220, 32);\n' % INSTALL}
        self.refused(m, 'lacks code pin(s) the DisplayHost build needs: code.more')

    def test_an_island_the_table_sizes_differently_refuses(self):
        self.refused(lambda p: p['table']['islands'][0].__setitem__('sizes', [16]), 'islands differ')

    def test_a_source_helper_without_its_declaration_refuses(self):
        def m(p):
            p['extra_source'] = {'arm-display/new.c': 'static void g(void) { dh_code_same(0, 0, 32); }\n'}
        self.refused(m, 'new.c calls dh_code_same but declares no DH_CACHE_CODE')

    def test_a_malformed_declaration_refuses(self):
        def m(p):
            p['extra_source'] = {'arm-display/bad.c': 'DH_CACHE_TEXT("x", "%s", OFF, OFF, 4);\n' % INSTALL}
        self.refused(m, "offset 'OFF' is not a literal number")

    def test_missing_displayhost_sources_refuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir, view, src, tables = build(tmp)
            v = pins.check(cache_dir, view, src / 'nowhere', tables)
        self.assertFalse(v['ok'])
        self.assertIn('DisplayHost source arm-display missing', v['reason'])

    def test_the_table_of_another_build_is_not_used(self):
        v = self.refused(lambda p: p.__setitem__('build', 'FAKE2'), 'no DisplayHost pin table for runtime FAKE2 (have FAKE1.json)')
        self.assertIsNone(v['table'])

    def test_a_table_naming_another_runtime_refuses(self):
        self.refused(lambda p: p['table'].__setitem__('runtime', 'FAKE9'), "table runtime 'FAKE9' is not the view's build FAKE1")

    def test_another_schema_refuses(self):
        self.refused(lambda p: p['table'].__setitem__('schema', 'frostline-displayhost-cache-pins/1'), 'need ' + pins.SCHEMA)

    def test_no_build_version_refuses(self):
        self.refused(lambda p: p.__setitem__('build', None), 'no runtime build version')

    def test_an_image_without_a_pinned_uuid_refuses(self):
        self.refused(lambda p: p['table']['images']['Far'].pop('uuid'), 'image Far needs install, sha256 and uuid')

    def test_an_image_whose_uuid_is_not_the_tables_refuses(self):
        self.refused(lambda p: p['table']['images']['Far'].__setitem__('uuid', '00' * 16), "on-disk LC_UUID is not the table's")

    def test_an_image_whose_file_is_not_the_tables_refuses(self):
        self.refused(lambda p: p['table']['images']['Img'].__setitem__('sha256', '0' * 64), "on-disk SHA-256 is not the table's")

    # ---- layer 3 12-12: the kit's own build is pinned by its sites, never by its file ----
    def test_a_kit_build_row_takes_a_rebuilt_file_whose_sites_hold(self):
        rebuilt = b'\x00stabs and LC_RPATH of another build'
        with patch.object(pins, 'KIT_BUILT', frozenset({INSTALL})):
            def kit(p):
                p['disk'].extend(rebuilt)
                p['table']['images']['Img'] = {'install': INSTALL, 'kit_build': True}
            v = self.run_check(kit)
            self.assertTrue(v['ok'], v)

            def pinned(p):   # the same file under a whole-file pin of the build before
                p['table']['images']['Img']['sha256'] = hashlib.sha256(bytes(p['disk'])).hexdigest()
                p['disk'].extend(rebuilt)
            self.refused(pinned, "on-disk SHA-256 is not the table's")

    def test_a_kit_build_row_still_refuses_a_changed_site(self):
        with patch.object(pins, 'KIT_BUILT', frozenset({INSTALL})):
            def kit(p, also):
                p['table']['images']['Img'] = {'install': INSTALL, 'kit_build': True}
                also(p)
            self.refused(lambda p: kit(p, lambda q: q.__setitem__('after', lambda c: c.__setitem__(0x4000 + 0x1101, 0x55))),
                         'pin.text: cache bytes')
            self.refused(lambda p: kit(p, lambda q: q['table']['sites'][0].__setitem__('bytes', '00' * 8)), 'on-disk bytes')

    def test_kit_build_cannot_unpin_an_apple_image(self):
        """only the core's own libraries may be kit_build: an Apple framework's row keeps its sha256 and uuid"""
        self.assertEqual(pins.KIT_BUILT, {'/usr/lib/system/libsystem_platform.dylib', '/usr/lib/system/libsystem_pthread.dylib',
                                          '/usr/lib/system/libsystem_kernel.dylib'})
        for row in ({'install': INSTALL, 'kit_build': True},
                    {'install': '/System/Library/Frameworks/QuartzCore.framework/QuartzCore', 'kit_build': True}):
            self.refused(lambda p, row=row: p['table']['images'].__setitem__('Img', row), 'is marked kit_build')
        with patch.object(pins, 'KIT_BUILT', frozenset({INSTALL})):
            for row in ({'install': INSTALL, 'kit_build': 'yes'}, {'install': INSTALL, 'kit_build': True, 'sha256': '0' * 64},
                        {'install': INSTALL, 'kit_build': True, 'uuid': UUID.hex()}):
                self.refused(lambda p, row=row: p['table']['images'].__setitem__('Img', row), 'is marked kit_build')

    # ---- fix-1215 P1: code windows, exact rewrites proven by their targets ----
    def test_the_same_opcode_and_registers_with_another_immediate_refuse(self):
        def m(p):
            p['live_code'][1] = 0xf9401501   # ldr x1, [x8, #0x28]: another slot
        self.refused(m, 'code.w: %s +0x1200: word 1 target' % INSTALL)

    def test_a_got_load_made_the_address_of_another_target_refuses(self):
        def m(p):
            p['live_code'][3] = 0x91104122   # add x2, x9, #0x410
        self.refused(m, 'word 3 target')

    def test_an_immediate_without_its_adrp_refuses(self):
        def m(p):   # the review's probe: add x0, x0, #0x10 -> #0xfff, no relocation context
            p['disk'][0x1218:0x121c] = struct.pack('<I', 0x91004000)
            p['live_code'][6] = 0x913ffc00
        self.refused(m, 'word 6 91004000 -> 913ffc00 is not a proven rewrite')

    def test_a_sub_for_an_add_refuses(self):
        def m(p):
            p['live_code'][5] = 0xd101014a   # sub x10, x10, #0x40
        self.refused(m, 'word 5 9101014a -> d101014a is not a pair rewrite')

    def test_an_adrp_into_another_register_refuses(self):
        def m(p):
            p['live_code'][0] = p['live_code'][0] | 1   # adrp x9
        self.refused(m, 'word 0 adrp ->')

    # ---- fix-1215 P1: islands only in owned, executable, reachable slack ----
    def test_slack_that_is_not_zero_refuses(self):
        self.refused(lambda p: p.__setitem__('after', lambda c: c.__setitem__(0x4000 + 0x3f00 + 8, 1)), 'is not all zero')

    def test_islands_larger_than_the_slack_refuse(self):
        def m(p):
            p['table']['islands'][0]['sizes'] = [16] * 15 + [32]
            p['source'] = p['source'].replace('DH_CACHE_ISLAND("isl.a", "%s", 0x1100, 16, 0x1100);' % INSTALL, '\n'.join(
                'DH_CACHE_ISLAND("isl.a%d", "%s", 0x1100, 16, 0x1100);' % (k, INSTALL) for k in range(15)))
        self.refused(m, 'no reservation of 272')

    def test_a_segment_of_another_image_over_the_slack_refuses(self):
        def m(p):   # the review's case: a declared segment begins at the slack's first byte (zero-filled, so zero alone passes)
            n = CBASE + 0x9000
            extra = seg('__DATA', 0x100000 + (TEXT_AT + 0x3f00 - n), 0x40, 0, 0)
            p['neighbour'] = far_header(0x100000, flags=0x80000000, extra=[extra])
        self.refused(m, 'overlaps an occupied range')

    def test_a_read_only_mapping_refuses(self):
        self.refused(lambda p: p.__setitem__('text_prot', (1, 1)), 'is not R-X text (init 1, max 1)')

    def test_valid_slack_out_of_branch_reach_refuses(self):
        def m(p):
            p['table']['islands'][0]['hosts'] = ['Far']   # zero, owned by no one, R-X: but 128 MiB from the sites
        v = self.refused(m, 'Far: 256 bytes free or out of reach')
        with tempfile.TemporaryDirectory() as tmp:   # the same slack in reach is a valid reservation
            cache_dir, _view, _s, _t = build(tmp, m)
            cache = pins.Cache(cache_dir)
            self.assertEqual(pins.reservation(cache, FAR, pins.occupied(cache)), (FAR_AT + 0xf00, FAR_AT + 0x1000))
        self.assertFalse(v['reservations'])

    def test_a_cache_the_runtime_brings_gives_each_patched_image_room_on_its_own_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = build(tmp)[0]
            self.assertEqual(pins.own_islands(cache_dir, (INSTALL, FAR)), '%s>%s@0x3f00+0x100;%s>%s@0xf00+0x100' % (INSTALL, INSTALL, FAR, FAR))
            with self.assertRaisesRegex(pins.Refuse, 'is in the cache 0 times'):
                pins.own_islands(cache_dir)   # the images DisplayHost patches are not in this synthetic cache

        def no_room(p):
            p['after'] = lambda c: c.__setitem__(0x4000 + 0x3f00 + 8, 1)
        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(pins.Refuse, 'is not all zero'):
            pins.own_islands(build(tmp, no_room)[0], (INSTALL,))

    def test_the_cache_header_tables_are_occupied(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = pins.Cache(build(tmp)[0])
            self.assertIn((CBASE, TEXT_AT), pins.occupied(cache))


class RewriteRule(unittest.TestCase):
    """rewrite_window alone: the three rewrites by exact encoding, each proven by its target"""

    def run_rule(self, d, l, slots=None):
        tr = lambda off, n: 0x10000 + off   # noqa: E731 - every on-disk offset moves by 0x10000
        ld = lambda a: (slots or {}).get(a)  # noqa: E731
        return pins.rewrite_window(d, l, len(d), 0x1000, 0x1000, tr, ld)

    def test_rules(self):
        d = [adrp(8, 1), 0xf9400901]                          # adrp x8, +1 page; ldr x1, [x8, #0x10] -> disk 0x2010
        self.assertIsNone(self.run_rule(d, [adrp(8, 0x11), 0xf9400901]))                 # live 0x12010 = translated
        self.assertIn('target', self.run_rule(d, [adrp(8, 0x11), 0xf9400d01]))           # another slot
        self.assertIn('target', self.run_rule(d, [adrp(8, 0x12), 0xf9400901]))           # another page
        self.assertIsNone(self.run_rule(d, [adrp(8, 0x4), 0x91004101], {0x12010: 0x5010}))   # GOT -> add of its pointer
        self.assertIn('target', self.run_rule(d, [adrp(8, 0x4), 0x91004101], {0x12010: 0x5020}))
        self.assertIn('not a pair rewrite', self.run_rule(d, [adrp(8, 0x11), 0xb9400901]))   # 64-bit -> 32-bit load
        self.assertIn('without its pair', self.run_rule([adrp(8, 1), 0xd65f03c0], [adrp(8, 2), 0xd65f03c0]))
        self.assertIn('not a proven rewrite', self.run_rule([0xd503201f], [0x90000008]))        # nop -> adrp
        self.assertIn('not a proven rewrite', self.run_rule([0x94000010], [0x94000020]))        # bl: never


def node(path, predicate):
    return next(n for n in ast.walk(ast.parse(path.read_text())) if predicate(n))


class RunnerWiring(unittest.TestCase):
    """run.py, executed (fix-1215 P2): DisplayHost gets the cache variables and the reservations only on a PASS"""
    RUN = ROOT / 'runtime/app-runner/run.py'
    KEYS = ('DYLD_SHARED_CACHE_DIR', 'DYLD_SHARED_REGION', 'LINUX_DISPLAYHOST_DYLD_CACHE', 'LINUX_DISPLAYHOST_ISLANDS')

    def runner(self, root, verdict=None, admitted=True, args_extra=None, store=None, view='v1', receipt='r1', mounted='fake'):
        block = node(self.RUN, lambda n: isinstance(n, ast.If) and ast.unparse(n.test).startswith('args.dyld_cache_root is not None'))
        helpers = [node(self.RUN, lambda n: isinstance(n, ast.FunctionDef) and n.name == 'fl_switch')]   # the block is self-contained
        calls = []
        cache = NS(HOST_REL=[], tools=lambda *a: {}, generation=lambda *a: {}, key=lambda g: 'new',
                   link_host=lambda *a: [], link_roots=lambda *a: [])
        def admit(*a, **kw):
            if not admitted:
                raise FileNotFoundError('synthetic miss')
            return {'directory': '/cache/new', 'key': 'new', 'receipt_sha256': receipt}
        cache.admit = admit
        def check(directory, view, src):
            calls.append((directory, view, src))
            if isinstance(verdict, Exception):
                raise verdict
            return dict(verdict)
        real = pins
        stub = NS(check=check, islands_env=real.islands_env, DISPLAYHOST_SOURCES=('src',), TABLES=Path(root) / 'tables')
        args = NS(**dict(dict(dyld_cache_root=root, dyld_cache_tools=root, runtime_base_layer_receipt='base', runtime_receipt='runtime',
                  daemon_dyld_cache=False, dyld_cache_generate=False, displayhost_dyld_cache=True,
                  no_displayhost_dyld_cache=False, verdict_cache=root), **(args_extra or {})))
        ctx = dict(os=os, sys=sys, Path=Path, args=args, load=lambda name, path: stub if name == 'dh_cache_pins' else cache,
                   SRC=root, sha=lambda p: 'sha', runtime={'manifest_sha256': 'manifest'}, build={'artifacts': {'mldr': {'sha256': 'mldr'}}},
                   h=NS(MLDR='mldr'), record={'view_cache': {'state': 'reused', 'key': 'view'}}, env={'DYLD_ROOT_PATH': '/Volumes/SystemRoot/' + mounted},
                   verdict_module=NS(protected=True), _VERDICTS=NS(enabled=True), core={'capabilities': ['tpidrro-shared-cache']}, files={'usr/lib/dyld': 'dyld'}, guest_roots=[],
                   prefix=root, preparation_stage=lambda *a: None, dyld_cache_pending=None, dyld_cache_leases=[], overlay_doc=None, shutil=None, json=json)
        if store is not None:   # a start on a machine: the protected store, and the view's own identity
            ctx['_VERDICTS'] = store
            ctx['record']['resource_view'] = {'view_generation': {'key': 'view', 'identity': view}}
        exec(compile(ast.Module(body=helpers + [block], type_ignores=[]), '<run.py>', 'exec'), ctx)
        return ctx, calls

    PASS = {'ok': True, 'reason': None, 'reservations': [{'site': '/a', 'host': '/b', 'rel': 0x3f00, 'len': 0x100}]}

    def env_of(self, **kw):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'FROSTLINE_DYLD_CARRY': '0'}, clear=True), \
                patch.object(sys, 'argv', ['run.py']):
            ctx, calls = self.runner(Path(tmp), **kw)
            env = {k: v for k, v in ctx['env'].items() if k != 'DYLD_ROOT_PATH'}
            return env, ctx['record'].get('displayhost_cache'), calls, Path(tmp)

    def test_a_pass_sets_the_cache_and_the_reservations(self):
        env, rec, calls, root = self.env_of(verdict=self.PASS)
        self.assertEqual(calls, [('/cache/new', '/fake', root)])   # the view, and the sealed sources (SRC) the check reads
        self.assertEqual(rec['state'], 'mapped')
        self.assertEqual(env['DYLD_SHARED_CACHE_DIR'], '/Volumes/SystemRoot/cache/new')
        self.assertEqual(env['LINUX_DISPLAYHOST_ISLANDS'], '/a>/b@0x3f00+0x100')
        self.assertEqual((env['DYLD_SHARED_REGION'], env['LINUX_DISPLAYHOST_DYLD_CACHE']), ('private', '1'))

    def test_the_answer_is_kept_for_the_same_cache_view_sources_and_tables(self):
        spec = importlib.util.spec_from_file_location('pins_verdicts', ROOT / 'runtime/ui-runtime-inputs/verdicts.py')
        V = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(V)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'FROSTLINE_DYLD_CARRY': '0'}, clear=True), \
                patch.object(sys, 'argv', ['run.py']), patch.object(V, 'RACY_S', -1), \
                patch.object(V, 'LOCAL_FS', frozenset(V._mount_types().values())):
            root = Path(tmp)
            for folder in ('src/deep', 'tables', 'store'):
                (root / folder).mkdir(parents=True)
            (root / 'store').chmod(0o700)
            (root / 'src/deep/a.h').write_text('pins')
            (root / 'tables/t.json').write_text('{}')

            places = iter(range(100))

            def start(verdict=self.PASS, **kw):   # a start of its own: its view mounted elsewhere, the store read anew and written at its end
                store = V.Store(root / 'store', [])
                self.assertTrue(store.enabled, store.reason)
                ctx, calls = self.runner(root, verdict=verdict, store=store, mounted='dn-%d/p' % next(places), **kw)
                store.flush()
                rec = ctx['record']['displayhost_cache']
                self.assertEqual(rec.get('reason'), verdict['reason'])
                self.assertEqual(ctx['env'].get('LINUX_DISPLAYHOST_ISLANDS'), '/a>/b@0x3f00+0x100' if verdict['ok'] else None)
                self.assertEqual(rec['state'], 'mapped' if verdict['ok'] else 'uncached')
                return len(calls), bool(rec.get('kept'))
            asked, kept = (1, False), (0, True)
            self.assertEqual([start(), start(), start()], [asked, kept, kept])
            for change in ({'view': 'v2'}, {'receipt': 'r2'}):
                self.assertEqual([start(**change), start(**change)], [asked, kept], change)
            self.assertEqual([start(), start()], [asked, kept])
            for path in ('src/deep/a.h', 'tables/t.json'):
                (root / path).write_text((root / path).read_text())   # the same bytes: what changed is when
                self.assertEqual([start(), start()], [asked, kept], path)
            (root / 'src/b.h').write_text('')
            self.assertEqual([start(), start()], [asked, kept])
            (root / 'src/b.h').unlink()
            refused = {'ok': False, 'reason': 'planted'}
            self.assertEqual([start(refused), start(refused), start(), start()], [asked, asked, asked, kept])   # a refusal is never kept
            with patch.object(V, 'RACY_S', 3600):   # too young to be told from a change that follows at once
                self.assertEqual([start(view='v3'), start(view='v3')], [asked, asked])
            with patch.object(V, 'MAX_AGE_S', 0):
                self.assertEqual(start(), asked)

    def test_a_refusal_a_checker_error_and_a_pass_without_reservations_change_nothing(self):
        for verdict in ({'ok': False, 'reason': 'planted'}, RuntimeError('planted'), dict(self.PASS, reservations=[])):
            env, rec, _calls, _r = self.env_of(verdict=verdict)
            self.assertFalse(any(k in env for k in self.KEYS), (verdict, env))
            self.assertEqual(rec['state'], 'uncached')
            self.assertTrue(rec['reason'])

    def test_no_admission_records_why_and_changes_nothing(self):
        env, rec, calls, _r = self.env_of(verdict=self.PASS, admitted=False)
        self.assertEqual(calls, [])
        self.assertFalse(any(k in env for k in self.KEYS))
        self.assertEqual(rec, {'ok': False, 'state': 'uncached', 'reason': 'no admitted cache (dyld cache not-admitted)'})

    def test_explicit_off_and_default_off_do_nothing(self):
        for extra in ({'no_displayhost_dyld_cache': True}, {'displayhost_dyld_cache': False}):
            env, rec, calls, _r = self.env_of(verdict=self.PASS, args_extra=extra)
            self.assertEqual((env, rec, calls), ({'LINUX_CHILD_DYLD_CACHE_DIR': '/Volumes/SystemRoot/cache/new'}, None, []), extra)   # the app's, as before

    def test_a_run_time_uncached_retry_downgrades_the_record(self):
        # REVIEW-1675 #1: launcher.c restarts DisplayHost uncached (stderr line) after run.py recorded `mapped`
        src = (ROOT / 'runtime/app-runner/run.py').read_text()
        launcher = (ROOT / 'runtime/arm-display/launcher.c').read_text()
        self.assertIn('frostline-dhcache uncached retry pid=', launcher)
        self.assertIn("line.startswith('frostline-dhcache uncached retry')", src)
        self.assertIn("state='uncached-retry', retried=dh_retries", src)

    def test_launch_tokens(self):
        src = (ROOT / 'canon/stack/runner/launch.py').read_text()
        self.assertIn("'dhcache', 'nodhcache'", src)
        self.assertIn("['--no-displayhost-dyld-cache'] if 'nodhcache' in tokens else ['--displayhost-dyld-cache']", src)   # default on since 4.38.1

    def test_launcher_keeps_the_marker_and_reservations_from_apps_and_daemons(self):
        src = (ROOT / 'runtime/arm-display/launcher.c').read_text()
        for key in ('LINUX_DISPLAYHOST_DYLD_CACHE', 'LINUX_DISPLAYHOST_ISLANDS'):
            self.assertIn('unsetenv("%s")' % key, src)
            self.assertIn('denv_unset(&e,"%s");' % key, src)
        self.assertIn('if(dh&&!strcmp(dh,"1")){ denv_unset(&e,"DYLD_SHARED_CACHE_DIR"); denv_unset(&e,"DYLD_SHARED_REGION"); }', src)
        main = src[src.index('int main(int argc,char **argv) {'):]
        self.assertLess(main.index('dh_islands_ready(why,sizeof(why))'), main.index('linux_display_guest_policy'))   # before any hook
        self.assertIn('execv(self,argv)', main[:main.index('linux_display_guest_policy')])
        self.assertLess(main.index('frostline-env dropped'), main.index('dh_islands_ready(why,sizeof(why))'))   # the re-executed image's "" entry


class RealTable(unittest.TestCase):
    """the 23F77 table lists exactly what the DisplayHost sources declare, and the declarations are the code's pins"""
    TABLE = ROOT / 'runtime/ui-runtime-inputs/dh_cache_pins/23F77.json'
    LITERAL = {'damage.shape-get-bounds', 'sdf-memo.rect', 'sdf-memo.supercircle',
               'hidden-skip.add-background-filters', 'secure-display.allowed-in-update'}

    def setUp(self):
        self.t = json.loads(self.TABLE.read_text())
        self.req = pins.required(ROOT / 'runtime')

    def source(self, rel):
        return (ROOT / 'runtime' / rel).read_text()

    def test_the_table_is_exactly_the_declared_set(self):
        pins.coverage(self.req, pins.table_set(self.t))
        self.assertEqual((len(self.req['text']), len(self.req['pointer']), len(self.req['scan']), len(self.req['code'])), (30, 11, 5, 13))
        self.assertEqual(sorted(self.req['island']), ['/System/Library/Frameworks/IOSurface.framework/IOSurface',
                                                      '/System/Library/Frameworks/QuartzCore.framework/QuartzCore',
                                                      '/usr/lib/system/libsystem_platform.dylib'])

    def test_the_table_names_its_build_schema_and_every_identity(self):
        self.assertEqual((self.t['schema'], self.t['runtime']), (pins.SCHEMA, self.TABLE.stem))
        for key, img in self.t['images'].items():
            if img.get('kit_build'):   # the kit's own build (layer 3 12-12): pinned by its sites
                self.assertIn(img['install'], pins.KIT_BUILT, key)
                continue
            self.assertRegex(img['sha256'], r'^[0-9a-f]{64}$', key)
            self.assertRegex(img['uuid'], r'^[0-9a-f]{32}$', key)
        self.assertEqual({k for k, v in self.t['images'].items() if v.get('kit_build')}, {'libsystem_platform'})
        used = {s['image'] for s in self.t['sites']} | {c['image'] for c in self.t['code']} | \
               {g['image'] for g in self.t['islands']} | {h for g in self.t['islands'] for h in g['hosts']}
        self.assertEqual(used, set(self.t['images']))

    def test_sources_pin_the_same_image_digests(self):
        imgs = {v['install'].rsplit('/', 1)[-1]: v['sha256'] for v in self.t['images'].values() if not v.get('kit_build')}
        self.assertIn(imgs['UIKitServices'], self.source('arm-uis-initialization/listener.m'))
        self.assertIn(imgs['BoardServices'], self.source('arm-uis-initialization/listener.m'))
        # libsystem_platform is the kit's own build: sw_fill18.h pins its hooks' offsets and entry bytes, never the file
        fill = self.source('arm-genuine-ca/sw_fill18.h')
        self.assertNotIn('dataWithContentsOfFile', fill)
        self.assertNotRegex(fill, r'[0-9a-f]{64}')
        self.assertIn('cv18-sw-fill refused hook=%s offset=+0x%lx at=+0x%lx want=%s got=%s rc=%d', fill)
        self.assertIn('#define CV18_REFUSED 1018', fill)
        self.assertIn(imgs['QuartzCore'], self.source('arm-genuine-ca/genuine_ca_output.m'))

    def test_every_declaration_is_a_pin_its_code_uses(self):
        """each declared offset appears in its file outside the declarations (the compile-time _Static_assert binds the
        ones spelled by a macro), and every method window a methodOrigin/loadPinnedFramework call compares is declared"""
        for d in pins.DISPLAYHOST_SOURCES:
            for path in sorted((ROOT / 'runtime' / d).rglob('*')):
                if path.suffix not in ('.c', '.m', '.h') or path.name == 'dh_image.h':
                    continue
                lines = path.read_text().splitlines()
                code = '\n'.join(l for l in lines if 'DH_CACHE_' not in l).lower()
                for line in lines:
                    m = pins.DECL.match(line)
                    if not m:
                        continue
                    a = pins._args(m.group(2))
                    off = int(a[3] if m.group(1) != 'ISLAND' else a[4], 0)
                    if a[2] != a[3 if m.group(1) != 'ISLAND' else 4]:
                        continue   # bound to its macro at compile time
                    if 'secure-display' in a[0]:
                        off += 4
                    self.assertTrue(re.search(r'0x0*%x\b' % off, code), (path.name, a[0], hex(off)))
        declared = {(i.rsplit('/', 1)[-1], o) for i, o, _l in self.req['code']}
        compared = set()
        files = {'arm-keyboard-service/keyboard_service.m', 'arm-hid-delivery/hid_delivery.m', 'arm-hid-delivery/hid_observer.m'}
        paths = {'_paths[0]': 'BaseBoard', '_paths[1]': 'BoardServices', '_paths[2]': 'BackBoardServices'}
        for rel in files:
            text = self.source(rel)
            arr = re.search(r'const uintptr_t offsets\[\]=\{([^}]*)\}', text).group(1).split(',')
            compared |= {(['BaseBoard', 'BoardServices', 'BackBoardServices'][k], int(x, 16)) for k, x in enumerate(arr)}
            for off, which in re.findall(r'(0x[0-9a-f]+),(_paths\[\d\])', text):
                compared.add((paths[which], int(off, 16)))
        listener = self.source('arm-uis-initialization/listener.m')
        for which, off in re.findall(r'loadPinnedFramework:_inputs\.(\w+)_path[\s\S]*?offset:(0x[0-9a-f]+)', listener):
            compared.add(({'uikit_services': 'UIKitServices', 'board_services': 'BoardServices'}[which], int(off, 16)))
        compared.add(('FrontBoardServices', int(re.search(r'CVOwnedOrientationSetterOffset=(0x[0-9a-f]+)',
                                                           self.source('arm-frontboard-provider/host_scene.m')).group(1), 16)))
        # display.c compares the export at its generated patch-anchor row (runtime_anchor_scan.py emit-c); 23F77's offset:
        compared.add(('libxpc.dylib', int(re.search(r'fl_anchor_uis_listener_port_23F77 = (0x[0-9a-f]+)', self.source('arm-display/display.c')).group(1), 16)))
        self.assertEqual(compared, declared)

    def test_literal_words_are_the_sources_words(self):
        for s in self.t['sites']:
            if s['id'] not in self.LITERAL:
                continue
            text = self.source(s['source']).lower()
            words = s['words'][:3] + s['words'][4:] if s['id'] == 'secure-display.allowed-in-update' else s['words']
            for w in words:   # secure-display: the table also pins the one word between the source's four
                self.assertIn('0x%s' % w.lower(), text, (s['id'], w))

    def test_every_island_user_places_its_island_through_dh_island(self):
        # A hook that declares a cache island but places its own page near the image (mmap with an address hint) cannot
        # reach a cached image: the branch range is the cache. sw_raster_pool.h did, so its pool was refused on the shared
        # cache ("no island in range") and every draw_polygon took the emulated dispatch_apply.
        users = {u.split()[0] for i in self.t['islands'] for u in i['users']}
        self.assertIn('sw_raster_pool.h', users)
        for name in users:
            text = self.source(('arm-display/' if name == 'iosurface_remote.c' else 'arm-genuine-ca/') + name)
            self.assertIn('dh_island(', text, name)
            self.assertNotRegex(text, r'mmap\(\s*\(void\s*\*\)\s*hint', name)

    def test_sw_fill_bytes_are_the_sources_bytes(self):
        text = self.source('arm-genuine-ca/sw_fill18.h')
        for s in self.t['sites']:
            if not s['id'].startswith('sw-fill.'):
                continue
            b = bytes.fromhex(s['bytes'])
            self.assertIn('{' + ','.join('0x%x' % x for x in b) + '}', text, s['id'])


if __name__ == '__main__':
    unittest.main()
