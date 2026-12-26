"""Slice 2 of iOS-as-data: patch anchors reach the injected C as a GENERATED table keyed by LC_UUID.

- The tree's GENERATED blocks equal what ``emit-c`` makes from the descriptors (drift test), and a changed
  descriptor or a hand-edited block is caught.
- The 26.5 (23F77) rows are byte-identical to the values the C carried by hand before this slice (B8).
- The generated C compiles warning-free and picks rows by LC_UUID (host cc; no Apple headers needed).
- ``resolve`` finds sites by symbol or pattern, never by hint (synthetic images), and on the genuine 23F77
  images when ``FROSTLINE_ANCHOR_IMAGES_23F77`` names a RuntimeRoot (lab only; skipped in CI).
"""
import contextlib
import copy
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

RUNTIMES = Path(__file__).resolve().parents[1]
REPO = RUNTIMES.parents[1].parent
sys.path.insert(0, str(RUNTIMES))
sys.path.insert(0, str(Path(__file__).resolve().parent / 'fixtures'))

import runtime_anchor_scan as S   # noqa: E402
import runtime_descriptor as RD   # noqa: E402
import make_macho                # noqa: E402

KEY = 'ios-26.5-23F77'

# The values the C held by hand at B8 (5f06e3767), copied from the deleted lines. Byte order is the C's.
B8 = {
    'pg_force': dict(uuid=bytes([0x12, 0x46, 0x36, 0x77, 0xBE, 0x34, 0x38, 0xF7, 0x9E, 0x11, 0x34, 0x21, 0xBB, 0xF3, 0x62, 0xFC]),
                     offset=0xc8c7d8, words=[0xd100c3ff, 0xa9014ff4, 0xa9027bfd, 0x910083fd, 0xb40004a0, 0xaa0003f3, 0x9000dfe8, 0xf947d508]),
    'frl_site': dict(uuid=bytes([0xE7, 0x4D, 0x7B, 0x62, 0x0A, 0xAC, 0x30, 0x13, 0xA5, 0x5B, 0xF1, 0x51, 0x35, 0xD4, 0xBD, 0x2E]),
                     offset=0x92854, words=[0x340003b7, 0x39424268, 0x362800a8, 0xaa1403e0, 0xaa1303e1, 0x52800402]),
    'frl_bw_resume': dict(offset=0x92870, words=[]),
    'frl_poll_path': dict(offset=0x928c8, words=[]),
    'frl_doobs': dict(offset=0x92204, words=[0xa9ba6ffc, 0xa90167fa, 0xa9025ff8, 0xa90357f6]),
    'gl_clip_entry': dict(uuid=bytes.fromhex('6c96af096c813cf89de797c14ed310df'), offset=0x12e40, words=[],
                          sha=bytes.fromhex('29af224ce4f2bf745e2cb15fe9166e310878d20a4b7376233c0db80adcc502db'), sha_bytes=16),
    # metal-batch-13, MEASURED on the 23F77 shared cache: MediaToolbox vmc2AdjustQualityOfService, its first 0x60 bytes
    'vmc_qos_entry': dict(uuid=bytes.fromhex('e31dc9b0d28231db8289a66feeb61540'), offset=0x9fb28, words=[],
                          sha=bytes.fromhex('7e086e6e9158dfbf455b5d7f0e252d81f5f4355e34f82f1553303409be765572'), sha_bytes=96),
    # metal-batch-15: the one-way IOSurface client's entries and position-independent bodies (resolved by symbol on lab 8)
    'iosurface_oneway_inc': dict(uuid=bytes.fromhex('535ad6ac99aa333693814b6876dd3756'), offset=0xb2e4, words=[],
                                 sha=bytes.fromhex('f88e8d41942497426475e4f18ba5ba0b98aea5e53955ef6ec30e4dc330dac254'), sha_bytes=16),
    'iosurface_oneway_inc_word': dict(uuid=bytes.fromhex('535ad6ac99aa333693814b6876dd3756'), offset=0xb2fc, words=[],
                                      sha=bytes.fromhex('1fa55dbf507326b8dfb793bd8406d9e659017b23b5bff94dc1d89feeb7865694'), sha_bytes=60),
    'iosurface_oneway_dec': dict(uuid=bytes.fromhex('535ad6ac99aa333693814b6876dd3756'), offset=0xb3a0, words=[],
                                 sha=bytes.fromhex('f88e8d41942497426475e4f18ba5ba0b98aea5e53955ef6ec30e4dc330dac254'), sha_bytes=16),
    'iosurface_oneway_dec_word': dict(uuid=bytes.fromhex('535ad6ac99aa333693814b6876dd3756'), offset=0xb3b8, words=[],
                                      sha=bytes.fromhex('02f95788f6c5071336c44926f4ca224720ad20bb1050ec999a688b5126ac0a86'), sha_bytes=60),
    'iosurface_oneway_in_use': dict(uuid=bytes.fromhex('535ad6ac99aa333693814b6876dd3756'), offset=0xb46c, words=[],
                                    sha=bytes.fromhex('93a76b4f6afeb22f553e1ad2f620b7cfe8b85bbe4b1b83adb5985f07f51e8c05'), sha_bytes=16),
    'iosurface_oneway_bulk': dict(uuid=bytes.fromhex('535ad6ac99aa333693814b6876dd3756'), offset=0xbd54, words=[],
                                  sha=bytes.fromhex('9793e5bb7f221e3b08e9c1072036fee6d8b6757bd0b6574757a5b2ed2397f93e'), sha_bytes=16),
    'iosurface_oneway_bulk_size': dict(uuid=bytes.fromhex('535ad6ac99aa333693814b6876dd3756'), offset=0xbd78, words=[],
                                       sha=bytes.fromhex('4962f7f56e94fe5c47d47d43ef3dda2dcce68e091a507dfe7ddbb697adc1fbbe'), sha_bytes=28),
    # display.c compared these 32 bytes at the export (as unsigned char[32]); as little-endian words:
    'uis_listener_port': dict(offset=0x22e04, words=list(struct.unpack('<8I', bytes([
        0xc1, 0xfe, 0xff, 0x17, 0x71, 0x8d, 0xff, 0x17, 0x08, 0x0c, 0x40, 0xf9, 0x29, 0x0c, 0x40, 0xf9,
        0x1f, 0x01, 0x09, 0xeb, 0xe0, 0x17, 0x9f, 0x1a, 0xc0, 0x03, 0x5f, 0xd6, 0x00, 0x60, 0x00, 0x91])))),
    'ls_register_application': dict(offset=0x17c7cc, words=[]),
    'ls_register_bundle_url': dict(offset=0x127918, words=[]),
    'cvia_table': dict(offset=0x337058, words=[]),
    'cvmin_table': dict(offset=0x336170, words=[]),
    'cvia_kernel_add': dict(offset=0x10a48c, words=[]),
    'cvia_kernel_subs': dict(offset=0x10a520, words=[]),
    'cvia_kernel_plusd': dict(offset=0x10ab8c, words=[]),
    'cvhid_abf': dict(offset=0xe7ed8, words=[0xd10283ff, 0xa9046ffc, 0xa90567fa, 0xa9065ff8]),
    # np1 r4 (after B8): SWContext vtable and the function its slot 91 holds (sw_surface_clear.h)
    'cvsc_vtable': dict(offset=0x343ba0, words=[]),
    'cvsc_create_surface': dict(offset=0x103d3c, words=[]),
    # np1 re-land of #2242: -[CAMetalLayer init]'s default-device call (FLIndiumMetal.mm fl_qc_pin)
    'qc_layer_default_device': dict(offset=0x19c81c, words=[0x9404597c, 0x94045c5a, 0xaa0003e1, 0xaa1403e0]),
    # glass 12-16: SWContext's inherited luma stub, Render::Update's capability words (sw_backdrop_luma.h) and scanline's
    # function case table adrp/add (sw_minify.h)
    'cvbl_calculate_luma': dict(offset=0x9788c, words=[]),
    'cvbl_update_caps': dict(offset=0xe8cbc, words=[0x52a000c8, 0x52a002ca, 0x3d810660, 0x9a880148]),
    'cvmin_cases': dict(offset=0x1066a8, words=[0xf0000dca, 0x9108994a, 0x100000eb, 0x78697948]),
    # glass-2 12-16: scanline's unit-1 test, unit-1 buffer, function load, case branch and plain vibrant case (sw_vibrant.h)
    'cvvb_unit1': dict(offset=0x1064cc, words=[0xd101d3a8, 0xb8500108, 0x36080548, 0x39405128, 0x7100111f, 0x540004e0, 0x39404929, 0x7100a93f]),
    'cvvb_buffer': dict(offset=0x1064f4, words=[0xd10223a9, 0xf8500129, 0xf90007e9, 0xb90007fa, 0x390003e8, 0xd100c3a8, 0xf8500100, 0xd10243a8]),
    'cvvb_load': dict(offset=0x106690, words=[0xd10123a8, 0xf8500108, 0x39404108, 0x51000509]),
    'cvvb_branch': dict(offset=0x1066b8, words=[0x8b08096b, 0xb0000dc8, 0xb0000dc9, 0xd0000dca, 0xd61f0160]),
    'cvvb_case': dict(offset=0x107fd4, words=[0xf8500115, 0x910282a4, 0xaa1703e0, 0xd10163a8, 0xf8500101, 0xd101c3a8, 0xf8500102, 0xaa1a03e3]),
    # 12-23: function 0x0c's case, which names the frame slots of a shadow's colour and picture (sw_cut_shadow.h)
    'cvcs_case': dict(offset=0x10725c, words=[0xd10193a8, 0xb8500108, 0x34005248, 0xaa1703e8, 0xd10203a9, 0xf8500129, 0xaa1a03ea, 0xd101c3ab]),
    # 12-23: the opacityPair filter's draw, and the quads that carry a colour (sw_opacity_pair.h)
    'cvop_draw': dict(offset=0xd209c, words=[0x3d8003e1, 0x94046ab3, 0xf9400a68, 0x52800aa9, 0x39004109, 0xf9400a68, 0x3dc003e0, 0x4e040400]),
    'cvop_quads': dict(offset=0xd20bc, words=[0x3c818100, 0xaa1303e0, 0xaa1403e1, 0x4ea81d00, 0x94046b42]),
    'cvop_colour': dict(offset=0x1ecc30, words=[0xd10303ff, 0x6d0623e9, 0xa90767fa, 0xa9085ff8, 0xa90957f6, 0xa90a4ff4, 0xa90b7bfd, 0x9102c3fd]),
}
B8['frl_bw_resume']['uuid'] = B8['frl_poll_path']['uuid'] = B8['frl_doobs']['uuid'] = B8['frl_site']['uuid']
# MEASURED on the 23F77 RuntimeRoot (B8 did not key these by UUID; the rows now are):
B8['uis_listener_port']['uuid'] = bytes.fromhex('ff603b08461e35c482e63ad8e5d12848')                  # libxpc.dylib
for n in ('ls_register_application', 'ls_register_bundle_url'):
    B8[n]['uuid'] = bytes.fromhex('27d2320d91df3974a815fbee4375327a')                              # CoreServices
for n in ('cvia_table', 'cvia_kernel_add', 'cvia_kernel_subs', 'cvia_kernel_plusd', 'cvmin_table', 'cvhid_abf',
          'cvsc_vtable', 'cvsc_create_surface', 'qc_layer_default_device', 'cvbl_calculate_luma', 'cvbl_update_caps',
          'cvmin_cases', 'cvvb_unit1', 'cvvb_buffer', 'cvvb_load', 'cvvb_branch', 'cvvb_case', 'cvcs_case', 'cvop_draw', 'cvop_quads', 'cvop_colour'):
    B8[n]['uuid'] = bytes.fromhex('8be360dff68a37c799eeddaf3da9a99f')                              # QuartzCore
# Compile-time constants DH_CACHE_* asserts against (dh_cache_pins/23F77.json lists the same literals).
B8_CONSTS = {'cvia_table': 0x337058, 'cvmin_table': 0x336170, 'cvhid_abf': 0xe7ed8, 'uis_listener_port': 0x22e04,
             'cvsc_vtable': 0x343ba0, 'cvbl_update_caps': 0xe8cbc, 'cvmin_cases': 0x1066a8, 'cvvb_unit1': 0x1064cc,
             'cvvb_buffer': 0x1064f4, 'cvvb_load': 0x106690, 'cvvb_branch': 0x1066b8, 'cvvb_case': 0x107fd4,
             'cvcs_case': 0x10725c, 'cvop_draw': 0xd209c, 'cvop_quads': 0xd20bc, 'cvop_colour': 0x1ecc30}


def descriptors():
    return list(RD.catalog()['docs'].values())


def c_anchors(d):
    return {a['c']['name']: a for a in d['patch_anchors'] if a.get('c')}


class GeneratedBlocksMatchDescriptors(unittest.TestCase):
    def test_tree_is_in_sync(self):
        self.assertEqual(S.emit_c_drift(descriptors(), REPO), [])

    def test_changed_offset_is_drift(self):
        docs = copy.deepcopy(descriptors())
        d = next(x for x in docs if x['key'] == KEY)
        a = next(a for a in d['patch_anchors'] if a.get('c', {}).get('name') == 'pg_force')
        a['offset_hint'] += 4
        a['offset_hint_hex'] = '0x%x' % a['offset_hint']
        problems = S.emit_c_drift(docs, REPO)
        self.assertEqual(problems, ['runtime/linux-ui-observer/passthrough_gate.m: GENERATED block differs from the '
                                    'descriptors (run emit-c --write)'])

    def test_a_later_build_only_adds_lines_of_its_own_to_the_c(self):
        alone, together = S.c_blocks([RD.load_descriptor(KEY)]), S.c_blocks(descriptors())
        its_own = set(together) - set(alone)   # a place that only a later build has: no row of the default is in such a file
        self.assertEqual(its_own, {'runtime/arm-genuine-ca/display_scale.h'})
        self.assertEqual(set(alone) - set(together), set())
        for file in its_own:
            self.assertNotIn('{"%s"' % KEY, together.pop(file))
        names = [n for d in descriptors() if d['key'] != KEY for n in ('{"%s"' % d['key'], '_%s =' % d['runtime']['build'])]
        self.assertTrue(names)
        for file, block in together.items():
            self.assertEqual([x for x in block.splitlines() if not any(n in x for n in names)], alone[file].splitlines(), file)

    def test_hand_edit_and_stray_block_are_drift(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            for rel in S.c_blocks(descriptors()):
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(REPO / rel, root / rel)
            (root / 'canon/stack').mkdir(parents=True)
            rel = 'runtime/linux-ui-observer/runloop_fairness.m'
            text = (root / rel).read_text()
            (root / rel).write_text(text.replace('0x92854,', '0x92858,', 1))
            stray = root / 'runtime/other/x.c'
            stray.parent.mkdir(parents=True)
            stray.write_text(S.GEN_BEGIN + '\n' + S.GEN_END + '\n')
            self.assertEqual(sorted(S.emit_c_drift(descriptors(), root)), [
                'runtime/linux-ui-observer/runloop_fairness.m: GENERATED block differs from the descriptors (run emit-c --write)',
                'runtime/other/x.c: GENERATED block that no anchor names'])

    def test_every_consumer_file_has_one_block_and_no_hand_constant(self):
        hand = ['0xc8c7d8', '0x92854', '0x92870', '0x928c8', '0x92204', '0x12e40', '0x22e04', '0x17c7cc', '0x127918',
                '0x10a48c', '0x10a520', '0x10ab8c', '6c96af096c813cf8', '881bf664546a48e7']
        for rel in S.c_blocks(descriptors()):
            text = (REPO / rel).read_text()
            self.assertEqual(text.count(S.GEN_BEGIN), 1, rel)
            head, rest = text.split(S.GEN_BEGIN)
            tail = rest.split(S.GEN_END)[1]
            for value in hand:   # outside the GENERATED block only comments and DH_CACHE_* pin literals cite a 23F77 offset
                for line in (head + tail).splitlines():
                    if line.startswith('DH_CACHE_'):   # dh_cache_pins/<build>.json's declaration, asserted against the row
                        continue
                    code = line.split('//')[0].split('/*')[0]
                    if line.lstrip().startswith(('*', '/*', '//')):
                        continue
                    self.assertNotIn(value, code, '%s: hand-written anchor value %s in %r' % (rel, value, line))

    def test_c_field_is_validated(self):
        d = copy.deepcopy(RD.load_descriptor(KEY))
        a = next(a for a in d['patch_anchors'] if a.get('c'))
        a['c'] = {'file': '../etc/passwd', 'name': 'Bad-Name'}
        a.pop('uuid')
        problems = ' | '.join(RD.validate_descriptor(d))
        self.assertIn('.c.file: expected a runtime/ C source path', problems)
        self.assertIn('.c.name: expected a lowercase C identifier', problems)
        self.assertIn('a C anchor needs uuid and offset_hint', problems)


class Rows23F77AreTheB8Values(unittest.TestCase):
    def test_rows_byte_identical(self):
        anchors = c_anchors(RD.load_descriptor(KEY))
        self.assertEqual(set(anchors), set(B8))
        for name, want in B8.items():
            a = anchors[name]
            with self.subTest(name):
                self.assertEqual(bytes.fromhex(a['uuid']), want['uuid'])
                self.assertEqual(a['offset_hint'], want['offset'])
                words = [int(w, 16) for w in a['pattern_hex'].split()] if a.get('pattern_hex') else []
                self.assertEqual(words, want['words'])
                self.assertEqual(bytes.fromhex(a['pattern_sha256']) if a.get('pattern_sha256') else None, want.get('sha'))
                self.assertEqual(a.get('pattern_bytes') if a.get('pattern_sha256') else None, want.get('sha_bytes'))
                self.assertEqual(bool(a['c'].get('const')), name in B8_CONSTS)

    def test_generated_text_carries_the_b8_values(self):
        blocks = S.c_blocks(descriptors())
        text = '\n'.join(blocks.values())
        for name, want in B8.items():
            row = '{"%s", {%s}, 0x%x, %d, {%s}' % (KEY, ','.join('0x%02x' % b for b in want['uuid']), want['offset'],
                                                   len(want['words']), ','.join('0x%08x' % w for w in want['words']) or '0')
            self.assertIn(row, text, name)
        for name, value in B8_CONSTS.items():
            self.assertIn('enum { fl_anchor_%s_23F77 = 0x%x };' % (name, value), text)


@unittest.skipUnless(shutil.which('cc'), 'no host C compiler')
class GeneratedCCompilesAndPicksByUUID(unittest.TestCase):
    def test_lookup(self):
        blocks = S.c_blocks(descriptors())
        anchors = c_anchors(RD.load_descriptor(KEY))
        checks = []
        for name, a in sorted(anchors.items()):
            u = ','.join('0x%02x' % b for b in bytes.fromhex(a['uuid']))
            checks.append('{ static const uint8_t u[16] = {%s}; uint8_t *h = header(u);\n'
                          '  const fl_anchor_row *r = FL_ANCHOR(%s, h);\n'
                          '  if (!r || r->offset != 0x%xu || strcmp(r->runtime, "%s")) { printf("miss %s\\n"); bad++; }\n'
                          '  h[32 + 8 + 16 + 8] ^= 1; if (FL_ANCHOR(%s, h)) { printf("wrong-uuid %s\\n"); bad++; }\n'
                          '  h[32 + 8 + 16 + 8] ^= 1; h[0] = 0; if (FL_ANCHOR(%s, h)) { printf("bad-magic %s\\n"); bad++; } }'
                          % (u, name, a['offset_hint'], KEY, name, name, name, name, name))
        src = '\n'.join(blocks.values()) + r'''
#include <stdio.h>
static uint8_t img[4096];
/* a mach_header_64 with an LC_SEGMENT_64-sized filler command, then LC_UUID */
static uint8_t *header(const uint8_t *uuid) {
    uint32_t h[8] = {0xfeedfacfu, 0x0100000c, 0, 6, 2, 72 + 24, 0, 0};
    memset(img, 0, sizeof img); memcpy(img, h, sizeof h);
    uint32_t filler[2] = {0x19, 72}; memcpy(img + 32, filler, 8);
    uint32_t lc[2] = {0x1b, 24}; memcpy(img + 32 + 72, lc, 8); memcpy(img + 32 + 72 + 8, uuid, 16);
    return img;
}
int main(void) { int bad = 0;
''' + '\n'.join(checks).replace('h[32 + 8 + 16 + 8]', 'h[32 + 72 + 8]') + '\nreturn bad; }\n'
        with tempfile.TemporaryDirectory() as t:
            c = Path(t) / 'anchors.c'
            c.write_text(src)
            exe = Path(t) / 'anchors'
            r = subprocess.run(['cc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-o', str(exe), str(c)],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr[-2000:])
            r = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual((r.returncode, r.stdout), (0, ''))


def _image(t, **kw):
    path = Path(t) / 'img'
    make_macho.build_image(path, **kw)
    return S.parse_macho(path)


PAT = 'd100c3ff a9014ff4 a9027bfd 910083fd'
PAT_BYTES = b''.join(struct.pack('<I', int(w, 16)) for w in PAT.split())
UUID = '00112233445566778899aabbccddeeff'


def _cache(folder: Path, install: str, symbols: dict[str, int]) -> None:
    """A one-image, one-mapping arm64 simulator cache: the image's __TEXT (PAT at 0x1000) and its __LINKEDIT symbol table."""
    vm, size, image = 0x1c0000000, 0x8000, 0x4000   # the cache's address and size; the image's header at vm + image
    blob = bytearray(size)
    blob[:16] = b'dyld_v1   arm64\0'
    struct.pack_into('<II', blob, 16, 0x200, 1)
    struct.pack_into('<QQQII', blob, 0x200, vm, size, 0, 5, 5)
    struct.pack_into('<II', blob, 0x1c0, 0x300, 1)
    struct.pack_into('<QQQII', blob, 0x300, vm + image, 0, 0, 0x400, 0)
    blob[0x400:0x400 + len(install)] = install.encode()
    names, table = b'\0', b''
    for name, offset in symbols.items():
        table += struct.pack('<IBBHQ', len(names), 0x0e, 1, 0, vm + image + offset)   # N_SECT, not external
        names += name.encode() + b'\0'
    at = image + 0x2000   # __LINKEDIT: the table, then the names
    blob[at:at + len(table) + len(names)] = table + names
    lc = struct.pack('<II16s', 0x1b, 24, bytes.fromhex(UUID))
    lc += struct.pack('<II16sQQQQiiII', 0x19, 152, b'__TEXT', vm + image, 0x2000, image, 0x2000, 5, 5, 1, 0)
    lc += struct.pack('<16s16sQQIIIIIIII', b'__text', b'__TEXT', vm + image + 0x1000, 0x100, image + 0x1000, 2, 0, 0, 0x80000400, 0, 0, 0)
    lc += struct.pack('<II16sQQQQiiII', 0x19, 72, b'__LINKEDIT', vm + at, 0x1000, at, 0x1000, 1, 1, 0, 0)
    lc += struct.pack('<IIIIII', 0x2, 24, at, len(symbols), at + len(table), len(names))
    blob[image:image + 32 + len(lc)] = struct.pack('<IiiIIIII', 0xfeedfacf, 0x0100000c, 0, 6, 4, len(lc), 0, 0) + lc
    blob[image + 0x1000:image + 0x1000 + len(PAT_BYTES)] = PAT_BYTES
    (folder / S.CACHE_BASE).write_bytes(blob)


class ResolveNeverTrustsTheHint(unittest.TestCase):
    def anchor(self, **kw):
        a = {'id': 'x', 'library': 'X', 'symbol': 'marker', 'kind': 'uuid_symbol_pattern', 'uuid': 'ff' * 16,
             'offset_hint': 0x9990, 'offset_hint_hex': '0x9990', 'pattern_hex': PAT}
        a.update(kw)
        return {k: v for k, v in a.items() if v is not None}

    def test_symbol(self):
        with tempfile.TemporaryDirectory() as t:
            img = _image(t, uuid_hex=UUID, pattern=PAT_BYTES, pattern_offset=0x1000)
            r = S.resolve_anchor(self.anchor(), img)
            self.assertEqual((r['status'], r['how'], r['offset'], r['uuid']), ('resolved', 'symbol', 0x1000, UUID))
            a = S.apply_resolved(self.anchor(), r, img)
            self.assertEqual((a['offset_hint'], a['offset_hint_hex'], a['uuid']), (0x1000, '0x1000', UUID))

    def test_pattern_when_symbol_is_gone(self):
        with tempfile.TemporaryDirectory() as t:
            img = _image(t, uuid_hex=UUID, pattern=PAT_BYTES, pattern_offset=0x1000, symbol=None)
            r = S.resolve_anchor(self.anchor(), img)
            self.assertEqual((r['status'], r['how'], r['offset']), ('resolved', 'pattern', 0x1000))

    def test_changed_words_need_a_human(self):
        with tempfile.TemporaryDirectory() as t:
            img = _image(t, uuid_hex=UUID, pattern=PAT_BYTES, pattern_offset=0x1000)
            r = S.resolve_anchor(self.anchor(pattern_hex='11111111 22222222'), img)
            self.assertEqual(r['status'], 'human')
            self.assertIn('words differ', r['detail'])

    def test_nothing_to_go_on_needs_a_human(self):
        with tempfile.TemporaryDirectory() as t:
            img = _image(t, uuid_hex=UUID, pattern=PAT_BYTES, pattern_offset=0x1000, symbol=None)
            r = S.resolve_anchor(self.anchor(pattern_hex=None, kind='symbol_offset'), img)
            self.assertEqual(r['status'], 'human')
            self.assertIn('no pattern to search', r['detail'])

    def test_pinned_identity_keeps_the_hint_only_for_the_same_image(self):
        with tempfile.TemporaryDirectory() as t:
            img = _image(t, uuid_hex=UUID, pattern=PAT_BYTES, pattern_offset=0x1000, symbol=None)
            a = self.anchor(pattern_hex=None, kind='image_offset', uuid=UUID, offset_hint=0x1000, offset_hint_hex='0x1000',
                            symbol='data', site_type='data')
            r = S.resolve_anchor(a, img)
            self.assertEqual((r['status'], r['how'], r['offset']), ('resolved', 'pinned identity', 0x1000))
            r = S.resolve_anchor(dict(a, uuid='ab' * 16), img)
            self.assertEqual(r['status'], 'human')

    def test_an_interior_site_that_moved_is_found_in_its_function(self):
        body = struct.pack('<4I', *[0xd503201f] * 4) + PAT_BYTES + struct.pack('<4I', *[0xd503201f] * 4)
        a = self.anchor(site_position='interior', symbol_offset=0x18, symbol_offset_hex='0x18')
        with tempfile.TemporaryDirectory() as t:   # the site is 0x10 into the function here, 0x18 where it was measured
            img = _image(t, uuid_hex=UUID, pattern=body, pattern_offset=0x1000, extra_symbols={'next': 0x1020})
            r = S.resolve_anchor(a, img)
            self.assertEqual((r['status'], r['how'], r['offset']), ('resolved', 'pattern in function', 0x1010))
            moved = S.apply_resolved(a, r, img)
            self.assertEqual((moved['symbol_offset'], moved['symbol_offset_hex']), (0x10, '0x10'))
        with tempfile.TemporaryDirectory() as t:   # the same words, but after the function's end
            img = _image(t, uuid_hex=UUID, pattern=body, pattern_offset=0x1000, extra_symbols={'next': 0x1010})
            self.assertEqual(S.resolve_anchor(a, img)['status'], 'human')
        with tempfile.TemporaryDirectory() as t:   # twice in the function: nothing says which one
            img = _image(t, uuid_hex=UUID, pattern=body + PAT_BYTES + body, pattern_offset=0x1000, extra_symbols={'next': 0x1070})
            self.assertEqual(S.resolve_anchor(a, img)['status'], 'human')

    def test_an_interior_site_with_no_pin_stays_with_the_build_it_was_measured_on(self):
        a = self.anchor(pattern_hex=None, kind='symbol_offset', site_position='interior', symbol_offset=8, symbol_offset_hex='0x8',
                        offset_hint=0x1008, offset_hint_hex='0x1008')
        with tempfile.TemporaryDirectory() as t:
            img = _image(t, uuid_hex=UUID, pattern=PAT_BYTES, pattern_offset=0x1000)
            r = S.resolve_anchor(a, img)
            self.assertEqual(r['status'], 'human')
            self.assertIn('no pin', r['detail'])
            r = S.resolve_anchor(dict(a, uuid=UUID), img)
            self.assertEqual((r['status'], r['how'], r['offset']), ('resolved', 'symbol+offset', 0x1008))

    def test_a_found_site_does_not_switch_a_patch_on(self):
        c, src = {'file': 'runtime/x.c', 'name': 'x'}, ['x', 'y', 'z']
        found = [self.anchor(uuid=UUID, c=c, note='measured on the other build', source='runtime/x.c:1')]
        kept = {'id': 'z', 'offset_hint': 4, 'c': c}   # by hand: the scan does not find it
        first = S.rows_to_write([kept], found, src)
        self.assertEqual([(a['id'], 'c' in a, 'note' in a, 'source' in a) for a in first], [('x', False, False, False), ('z', True, False, False)])
        first[0].update(c=c, note='the fields hold here too')   # a person looked at the patch behind it
        again = S.rows_to_write(first, found, src)
        self.assertEqual((again[0]['c'], again[0]['note'], again[1]), (c, 'the fields hold here too', kept))
        first[0]['verified'] = 'seen on a phone'
        for other in ({'offset_hint': 0x9999}, {'uuid': 'ab' * 16}, {'pattern_hex': '11111111 22222222'}):   # the scan finds another place now
            moved = S.rows_to_write(first, [dict(found[0], **other)], src)[0]
            self.assertEqual((moved.get('c'), moved.get('verified'), moved['note']), (None, None, 'the fields hold here too'), other)

    def test_a_scan_says_which_patch_it_switched_off(self):
        with tempfile.TemporaryDirectory() as t:
            _image(t, uuid_hex=UUID, pattern=PAT_BYTES, pattern_offset=0x1000)
            doc = json.loads((RUNTIMES / 'ios-26.5-23F77.json').read_text())
            row = self.anchor(uuid=UUID, c={'file': 'runtime/x.c', 'name': 'x'}, offset_hint=0x800, offset_hint_hex='0x800')
            doc['patch_anchors'] = [row]
            path = Path(t, 'ios-26.5-23F77.json')
            path.write_text(json.dumps(doc))
            image = next(p for p in Path(t).iterdir() if p.suffix != '.json')
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                S.main(['resolve', '--descriptor', str(path), '--image', '%s=%s' % (row['library'], image), '--write'])
            self.assertIn('MOVED    %s:' % row['id'], out.getvalue())
            self.assertNotIn('c', json.loads(path.read_text())['patch_anchors'][0])

    def test_a_cached_image_is_read_with_its_own_symbols(self):
        for stripped in (False, True):
            with self.subTest(stripped=stripped), tempfile.TemporaryDirectory() as t:
                _cache(Path(t), '/usr/lib/libX.dylib', {} if stripped else {'_static_function': 0x1000})
                img = S.parse_cache_image(t, '/usr/lib/libX.dylib')
                self.assertEqual((img['cached'], img['exports_only']), (True, stripped))
                r = S.resolve_anchor(self.anchor(symbol='static_function', pattern_hex='11111111 22222222'), img)
                self.assertIn('exports only' if stripped else 'words differ', r['detail'])
                r = S.resolve_anchor(self.anchor(symbol='static_function'), img)
                self.assertEqual((r['status'], r['how'], r['offset']), ('resolved', 'pattern' if stripped else 'symbol', 0x1000))

    def test_an_anchor_pinned_by_file_is_pinned_by_uuid_in_a_cache(self):
        a = self.anchor(symbol='static_function', kind='image_offset', pattern_hex=None, image_sha256='cd' * 32)
        del a['uuid']
        with tempfile.TemporaryDirectory() as t:   # an image that exists only in a cache has no file to hash
            _cache(Path(t), '/usr/lib/libX.dylib', {'_static_function': 0x1000})
            img = S.parse_cache_image(t, '/usr/lib/libX.dylib')
            r = S.apply_resolved(a, S.resolve_anchor(a, img), img)
        self.assertEqual((r['uuid'], r['offset_hint'], 'image_sha256' in r), (UUID, 0x1000, False))
        d = copy.deepcopy(RD.load_descriptor(KEY))
        d['patch_anchors'] = [r]
        self.assertEqual(RD.validate_descriptor(d), [])

    def test_export_trie(self):
        # root: no terminal, one edge "_f" -> node with terminal (flags 0, address 0x1234)
        node = bytes([3, 0x00, 0xb4, 0x24, 0])            # term size 3: flags 0, uleb 0x1234; no children
        root = bytes([0, 1]) + b'_f\0' + bytes([6])       # child at offset 6
        self.assertEqual(len(root), 6)
        self.assertEqual(S._export_trie(root + node, 0, len(root + node)), {'_f': 0x1234})


ROOT_23F77 = os.environ.get('FROSTLINE_ANCHOR_IMAGES_23F77')
LIBS = {
    'UIKitCore.framework/UIKitCore': 'System/Library/PrivateFrameworks/UIKitCore.framework/UIKitCore',
    'CoreFoundation.framework/CoreFoundation': 'System/Library/Frameworks/CoreFoundation.framework/CoreFoundation',
    'GLEngine': 'System/Library/Frameworks/OpenGLES.framework/GLEngine.bundle/GLEngine',
    '/usr/lib/system/libxpc.dylib': 'usr/lib/system/libxpc.dylib',
    'QuartzCore.framework/QuartzCore': 'System/Library/Frameworks/QuartzCore.framework/QuartzCore',
    'CoreServices.framework/CoreServices': 'System/Library/Frameworks/CoreServices.framework/CoreServices',
}


@unittest.skipUnless(ROOT_23F77, 'FROSTLINE_ANCHOR_IMAGES_23F77 (a 23F77 RuntimeRoot) not set')
class Resolve23F77GenuineImages(unittest.TestCase):
    def test_resolves_to_the_descriptor(self):
        d = RD.load_descriptor(KEY)
        parsed = {lib: S.parse_macho(Path(ROOT_23F77) / rel) for lib, rel in LIBS.items()}
        for a in d['patch_anchors']:
            with self.subTest(a['id']):
                img = parsed[a['library']]
                r = S.resolve_anchor(a, img)
                self.assertEqual(r['status'], 'resolved', r['detail'])
                self.assertEqual(S.apply_resolved(a, r, img), a)
                if a.get('c') and a.get('site_type', 'code') == 'code':   # code the C uses is found by symbol, not identity
                    self.assertIn(r['how'], ('symbol', 'symbol+offset'), a['id'])


if __name__ == '__main__':
    unittest.main()
