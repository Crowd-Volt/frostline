"""The anchor scanner must resolve anchors against real Mach-O structure and refuse drift.

Fixtures are synthetic thin arm64 Mach-O images built by ``fixtures/make_macho.py``; no Apple
bytes are committed or read.
"""
import contextlib
import copy
import hashlib
import io
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path

RUNTIMES = Path(__file__).resolve().parents[1]
REPO = RUNTIMES.parents[2]
sys.path.insert(0, str(RUNTIMES))
sys.path.insert(0, str(Path(__file__).resolve().parent / 'fixtures'))

import runtime_anchor_scan as S   # noqa: E402
import runtime_descriptor as RD   # noqa: E402
import make_macho                # noqa: E402

UUID = '00112233445566778899aabbccddeeff'
PATTERN_HEX = 'd100c3ff a9014ff4 a9027bfd 910083fd'
PATTERN = b''.join(struct.pack('<I', int(w, 16)) for w in PATTERN_HEX.split())


def image(tmp: str, **kw) -> dict:
    path = Path(tmp) / 'TestLib'
    make_macho.build_image(path, uuid_hex=kw.pop('uuid_hex', UUID), pattern=PATTERN,
                           pattern_offset=0x1000, symbol=kw.pop('symbol', 'marker'), **kw)
    return S.parse_macho(path)


def anchor(**kw) -> dict:
    a = {'id': 'test.anchor', 'library': 'TestLib', 'symbol': 'marker',
         'kind': 'uuid_symbol_pattern', 'uuid': UUID,
         'offset_hint': 0x1000, 'offset_hint_hex': '0x1000', 'pattern_hex': PATTERN_HEX}
    a.update(kw)
    return a


def tiny_descriptor(anchors, audit=None) -> dict:
    d = copy.deepcopy(RD.load_descriptor())
    d['patch_anchors'] = anchors
    d['status'] = 'complete' if anchors else 'partial'   # schema 2: a complete descriptor carries its anchors
    if audit is not None:
        d['audit'] = audit
    return d


def write_descriptor(tmp: str, d: dict) -> Path:
    p = Path(tmp) / 'descriptor.json'
    p.write_text(json.dumps(d))
    return p


def add_objc_class_metadata(
    img: dict,
    *,
    class_name: str,
    instance_methods: list[tuple[str, int]] = (),
    class_methods: list[tuple[str, int]] = (),
    category_instance_methods: list[tuple[str, int]] = (),
    category_class_methods: list[tuple[str, int]] = (),
    small: bool = True,
) -> dict:
    """Append synthetic arm64 Objective-C class/metaclass/category metadata to a parsed Mach-O."""
    base = img['image_base']
    data = bytearray(img['data'])

    def alloc(size: int, align: int = 8) -> int:
        pad = (-len(data)) % align
        if pad:
            data.extend(b'\0' * pad)
        off = len(data)
        data.extend(b'\0' * size)
        return off

    def write_cstr(text: str) -> int:
        raw = text.encode('ascii') + b'\0'
        off = alloc(len(raw), 1)
        data[off:off + len(raw)] = raw
        return base + off

    def write_method_list(methods: list[tuple[str, int]]) -> int:
        if not methods:
            return 0
        type_vm = write_cstr('v16@0:8')
        if small:
            entsize = 12
            flags_entsize = 0x80000000 | entsize
            ml_off = alloc(8 + entsize * len(methods), 4)
            struct.pack_into('<II', data, ml_off, flags_entsize, len(methods))
            for i, (sel, imp_vm) in enumerate(methods):
                sel_str_vm = write_cstr(sel)
                selref_off = alloc(8, 8)
                struct.pack_into('<Q', data, selref_off, sel_str_vm)
                entry_off = ml_off + 8 + i * entsize
                entry_vm = base + entry_off
                struct.pack_into(
                    '<iii',
                    data,
                    entry_off,
                    (base + selref_off) - entry_vm,
                    type_vm - (entry_vm + 4),
                    imp_vm - (entry_vm + 8),
                )
        else:
            entsize = 24
            ml_off = alloc(8 + entsize * len(methods), 8)
            struct.pack_into('<II', data, ml_off, entsize, len(methods))
            for i, (sel, imp_vm) in enumerate(methods):
                sel_str_vm = write_cstr(sel)
                entry_off = ml_off + 8 + i * entsize
                struct.pack_into('<QQQ', data, entry_off, sel_str_vm, type_vm, imp_vm)
        return base + ml_off

    name_vm = write_cstr(class_name)
    inst_ml_vm = write_method_list(list(instance_methods))
    cls_ml_vm = write_method_list(list(class_methods))

    inst_ro_off = alloc(72, 8)
    struct.pack_into('<IIIIQQQ', data, inst_ro_off, 0, 8, 16, 0, 0, name_vm, inst_ml_vm)
    meta_ro_off = alloc(72, 8)
    struct.pack_into('<IIIIQQQ', data, meta_ro_off, 1, 40, 40, 0, 0, name_vm, cls_ml_vm)

    meta_cls_off = alloc(40, 8)
    struct.pack_into('<QQQQQ', data, meta_cls_off, 0, 0, 0, 0, base + meta_ro_off)
    cls_off = alloc(40, 8)
    struct.pack_into('<QQQQQ', data, cls_off, base + meta_cls_off, 0, 0, 0, base + inst_ro_off)

    classlist_off = alloc(8, 8)
    struct.pack_into('<Q', data, classlist_off, base + cls_off)
    img['sections'].append(
        dict(name='__objc_classlist', segment='__DATA_CONST', addr=base + classlist_off, size=8, offset=classlist_off)
    )

    if category_instance_methods or category_class_methods:
        cat_name_vm = write_cstr('Extra')
        cat_inst_vm = write_method_list(list(category_instance_methods))
        cat_cls_vm = write_method_list(list(category_class_methods))
        cat_off = alloc(48, 8)
        struct.pack_into('<QQQQ', data, cat_off, cat_name_vm, base + cls_off, cat_inst_vm, cat_cls_vm)
        catlist_off = alloc(8, 8)
        struct.pack_into('<Q', data, catlist_off, base + cat_off)
        img['sections'].append(
            dict(name='__objc_catlist', segment='__DATA_CONST', addr=base + catlist_off, size=8, offset=catlist_off)
        )

    img['data'] = bytes(data)
    img['segments'][0]['filesize'] = len(data)
    img['segments'][0]['vmsize'] = max(img['segments'][0]['vmsize'], len(data))
    return img


class MachO(unittest.TestCase):
    def test_parses_uuid_symbols_and_sections(self):
        with tempfile.TemporaryDirectory() as t:
            img = image(t)
        self.assertEqual(img['uuid'].hex(), UUID)
        self.assertEqual(img['symbols']['marker'], 0x1000)
        self.assertEqual(img['image_base'], 0)
        self.assertEqual(img['segments'][0]['name'], '__TEXT')
        text = [s for s in img['sections'] if s['name'] == '__text'][0]
        self.assertEqual((text['addr'], text['offset'], text['size']), (0x1000, 0x1000, len(PATTERN)))

    def test_rejects_non_macho(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / 'x'
            p.write_bytes(b'not a mach-o at all')
            with self.assertRaises(S.ScanError):
                S.parse_macho(p)

    def test_vm_and_file_mapping_round_trip(self):
        with tempfile.TemporaryDirectory() as t:
            img = image(t)
        self.assertEqual(S.file_to_vm(img, 0x1000), 0x1000)
        self.assertEqual(S.vm_to_file(img, 0x1000), 0x1000)


class AnchorResolution(unittest.TestCase):
    def test_uuid_symbol_pattern_passes(self):
        with tempfile.TemporaryDirectory() as t:
            f = S.verify_anchor(anchor(), image(t))
        self.assertEqual(f['status'], 'pass', f)

    def test_wrong_uuid_fails(self):
        with tempfile.TemporaryDirectory() as t:
            f = S.verify_anchor(anchor(uuid='ff' * 16), image(t))
        self.assertEqual(f['status'], 'fail')
        self.assertIn('LC_UUID', f['detail'])

    def test_pattern_missing_at_symbol_fails(self):
        with tempfile.TemporaryDirectory() as t:
            f = S.verify_anchor(anchor(pattern_hex='11111111 22222222'), image(t))
        self.assertEqual(f['status'], 'fail')
        self.assertIn('not at symbol', f['detail'])

    def test_hint_mismatch_fails(self):
        with tempfile.TemporaryDirectory() as t:
            f = S.verify_anchor(anchor(offset_hint=0x2000, offset_hint_hex='0x2000'), image(t))
        self.assertEqual(f['status'], 'fail')
        self.assertIn('!= hint', f['detail'])

    def test_pattern_at_hint_with_shifted_symbol_fails(self):
        # Review P1: expected UUID and bytes at hint 0x1000, but named symbol at 0x1004 must fail.
        with tempfile.TemporaryDirectory() as t:
            path = Path(t) / 'ShiftedSym'
            make_macho.build_image(
                path, uuid_hex=UUID, pattern=PATTERN, pattern_offset=0x1000,
                symbol=None, extra_symbols={'marker': 0x1004},
            )
            img = S.parse_macho(path)
        f = S.verify_anchor(anchor(offset_hint=0x1000, offset_hint_hex='0x1000'), img)
        self.assertEqual(f['status'], 'fail', f)
        # Even if the same bytes also appear at 0x1004, the symbol entry disagrees with the hint.
        with tempfile.TemporaryDirectory() as t:
            path = Path(t) / 'DupPattern'
            make_macho.build_image(
                path, uuid_hex=UUID, pattern=PATTERN + PATTERN, pattern_offset=0x1000,
                symbol=None, extra_symbols={'marker': 0x1000 + len(PATTERN)},
            )
            img = S.parse_macho(path)
        f = S.verify_anchor(anchor(offset_hint=0x1000, offset_hint_hex='0x1000'), img)
        self.assertEqual(f['status'], 'fail', f)
        self.assertIn('!= hint', f['detail'])
        # Entry SHA-256 anchor also cross-checks the named symbol when present.
        with tempfile.TemporaryDirectory() as t:
            path = Path(t) / 'ShiftedSha'
            make_macho.build_image(
                path, uuid_hex=UUID, pattern=PATTERN, pattern_offset=0x1000,
                symbol=None, extra_symbols={'marker': 0x1004},
            )
            img = S.parse_macho(path)
        sha = anchor(kind='uuid_sha256_pattern', pattern_hex=None,
                     pattern_sha256=hashlib.sha256(PATTERN).hexdigest(), pattern_bytes=len(PATTERN))
        self.assertEqual(S.verify_anchor(sha, img)['status'], 'fail')

    def test_interior_site_cross_checks_symbol_and_delta(self):
        pad = b'\x1f\x20\x03\xd5' * 8    # 32 bytes (0x20) of arm64 NOPs before the interior site
        with tempfile.TemporaryDirectory() as t:
            path = Path(t) / 'CoreFoundation'
            make_macho.build_image(
                path, uuid_hex=UUID, pattern=pad + PATTERN, pattern_offset=0x1000,
                symbol=None, extra_symbols={'__CFRunLoopRun': 0x1000},
            )
            img = S.parse_macho(path)
        interior = anchor(
            symbol='__CFRunLoopRun', site_position='interior',
            symbol_offset=0x20, symbol_offset_hex='0x20',
            offset_hint=0x1020, offset_hint_hex='0x1020',
        )
        self.assertEqual(S.verify_anchor(interior, img)['status'], 'pass')
        # Wrong declared delta from symbol must fail.
        wrong_delta = dict(interior, symbol_offset=0x10, symbol_offset_hex='0x10')
        self.assertEqual(S.verify_anchor(wrong_delta, img)['status'], 'fail')
        # Without symbol_offset, interior site must still lie after the symbol and before any next symbol.
        no_delta = {k: v for k, v in interior.items() if k not in ('symbol_offset', 'symbol_offset_hex')}
        self.assertEqual(S.verify_anchor(no_delta, img)['status'], 'pass')
        img_intervening = copy.deepcopy(img)
        img_intervening['symbols']['_other_fn'] = 0x1010
        self.assertEqual(S.verify_anchor(no_delta, img_intervening)['status'], 'fail')
        # Interior site at or before the symbol entry must fail.
        img_at_entry = copy.deepcopy(img)
        img_at_entry['symbols']['__CFRunLoopRun'] = 0x1020
        self.assertEqual(S.verify_anchor(no_delta, img_at_entry)['status'], 'fail')
        # Stripped image still verifies the interior site by UUID + pattern at hint.
        img_stripped = copy.deepcopy(img)
        img_stripped['symbols'] = {}
        self.assertEqual(S.verify_anchor(interior, img_stripped)['status'], 'pass')

    def test_symbol_offset_passes_with_symtab_and_is_unverified_without(self):
        with tempfile.TemporaryDirectory() as t:
            f = S.verify_anchor(anchor(kind='symbol_offset', uuid=None, pattern_hex=None), image(t))
        self.assertEqual(f['status'], 'pass', f)
        with tempfile.TemporaryDirectory() as t:
            f = S.verify_anchor(anchor(kind='symbol_offset', uuid=None, pattern_hex=None),
                                image(t, symbol=None))
        self.assertEqual(f['status'], 'unverified', f)

    def test_image_sha256_gate(self):
        with tempfile.TemporaryDirectory() as t:
            img = image(t)
            good = anchor(kind='image_sha256_symbol_pattern', uuid=None, pattern_hex=None,
                          image_sha256=img['sha256'])
            self.assertEqual(S.verify_anchor(good, img)['status'], 'pass')
            bad = dict(good, image_sha256='0' * 64)
            self.assertEqual(S.verify_anchor(bad, img)['status'], 'fail')

    def test_pattern_sha256_gate(self):
        with tempfile.TemporaryDirectory() as t:
            good = anchor(kind='uuid_sha256_pattern', pattern_hex=None,
                          pattern_sha256=hashlib.sha256(PATTERN).hexdigest(),
                          pattern_bytes=len(PATTERN))
            self.assertEqual(S.verify_anchor(good, image(t))['status'], 'pass')
            bad = dict(good, pattern_sha256='f' * 64)
            self.assertEqual(S.verify_anchor(bad, image(t))['status'], 'fail')

    def test_stripped_sha256_and_image_offsets(self):
        with tempfile.TemporaryDirectory() as t:
            img = image(t, symbol=None, base=0x100000000)
            digest = hashlib.sha256(PATTERN).hexdigest()
            sha = anchor(kind='uuid_sha256_pattern', pattern_hex=None, pattern_sha256=digest, pattern_bytes=len(PATTERN))
            self.assertEqual(S.verify_anchor(sha, img)['status'], 'pass')
            self.assertEqual(S.verify_anchor(dict(sha, offset_hint=0x2000), img)['status'], 'fail')
            pinned = anchor(kind='image_offset', pattern_hex=None, uuid=None, image_sha256=img['sha256'], site_type='data')
            self.assertEqual(S.verify_anchor(pinned, img)['status'], 'pass')
            self.assertEqual(S.verify_anchor(dict(pinned, image_sha256='0' * 64), img)['status'], 'fail')
            self.assertEqual(S.verify_anchor(dict(pinned, offset_hint=0x2000), img)['status'], 'fail')

    def test_stripped_objc_method_requires_owner_class_and_method_kind(self):
        for small in (True, False):
            with tempfile.TemporaryDirectory() as t:
                img = add_objc_class_metadata(
                    image(t, symbol=None),
                    class_name='Workspace',
                    instance_methods=[('registerApp', 0x1000)],
                    class_methods=[('sharedWorkspace', 0x1004)],
                    category_instance_methods=[('extraInst', 0x1008)],
                    category_class_methods=[('extraCls', 0x100c)],
                    small=small,
                )
            inst = anchor(kind='objc_method_offset', pattern_hex=None, uuid=None,
                          symbol='-[Workspace registerApp]', offset_hint=0x1000, offset_hint_hex='0x1000')
            self.assertEqual(S.verify_anchor(inst, img)['status'], 'pass', small)
            # Review P2: wrong class and method kind for the same selector/IMP must fail.
            self.assertEqual(S.verify_anchor(dict(inst, symbol='+[Unrelated registerApp]'), img)['status'], 'fail', small)
            self.assertEqual(S.verify_anchor(dict(inst, symbol='+[Workspace registerApp]'), img)['status'], 'fail', small)
            self.assertEqual(S.verify_anchor(dict(inst, symbol='-[Unrelated registerApp]'), img)['status'], 'fail', small)
            self.assertEqual(S.verify_anchor(dict(inst, symbol='-[Workspace otherMethod]'), img)['status'], 'fail', small)
            self.assertEqual(S.verify_anchor(dict(inst, offset_hint=0x1004, offset_hint_hex='0x1004'), img)['status'], 'fail', small)
            # Class method owned by metaclass passes as '+' and fails as '-'.
            cls_m = dict(inst, symbol='+[Workspace sharedWorkspace]', offset_hint=0x1004, offset_hint_hex='0x1004')
            self.assertEqual(S.verify_anchor(cls_m, img)['status'], 'pass', small)
            self.assertEqual(S.verify_anchor(dict(cls_m, symbol='-[Workspace sharedWorkspace]'), img)['status'], 'fail', small)
            # Category instance and class methods preserve owner and method kind.
            cat_i = dict(inst, symbol='-[Workspace extraInst]', offset_hint=0x1008, offset_hint_hex='0x1008')
            cat_c = dict(inst, symbol='+[Workspace extraCls]', offset_hint=0x100c, offset_hint_hex='0x100c')
            self.assertEqual(S.verify_anchor(cat_i, img)['status'], 'pass', small)
            self.assertEqual(S.verify_anchor(dict(cat_i, symbol='+[Workspace extraInst]'), img)['status'], 'fail', small)
            self.assertEqual(S.verify_anchor(cat_c, img)['status'], 'pass', small)
            self.assertEqual(S.verify_anchor(dict(cat_c, symbol='-[Workspace extraCls]'), img)['status'], 'fail', small)

    def test_stripped_objc_without_class_metadata_is_unverified(self):
        # Bare selector/IMP bytes with no __objc_classlist/__objc_catlist cannot prove owner or kind.
        with tempfile.TemporaryDirectory() as t:
            img = image(t, symbol=None)
        data = bytearray(img['data'])
        data.extend(b'\0' * (0x1100 - len(data)))
        data[0x1080:0x108c] = b'registerApp\0'
        struct.pack_into('<iii', data, 0x1040, 0x40, 0x44, 0x1000 - 0x1048)
        img['data'] = bytes(data)
        img['segments'][0]['filesize'] = len(data)
        img['sections'].append(dict(name='__objc_const', segment='__DATA', addr=0x1040, size=12, offset=0x1040))
        a = anchor(kind='objc_method_offset', pattern_hex=None, uuid=None, symbol='-[Workspace registerApp]')
        self.assertEqual(S.verify_anchor(a, img)['status'], 'unverified')
        self.assertEqual(S.verify_anchor(dict(a, symbol='+[Unrelated registerApp]'), img)['status'], 'unverified')

    def test_mangled_cpp_symbol_cross_checks_hint_and_rejects_ambiguity(self):
        mangled = '__ZN2CA6Render7Updater23add_background_filters_ERNS1_11GlobalStateE'
        qc_anchor = anchor(
            kind='symbol_pattern', uuid=None,
            symbol='CA::Render::Updater::add_background_filters_',
            offset_hint=0x1000, offset_hint_hex='0x1000',
        )
        # Unambiguous mangled C++ symbol at 0x1000 matches pattern and hint.
        with tempfile.TemporaryDirectory() as t:
            path = Path(t) / 'QuartzCoreOk'
            make_macho.build_image(
                path, uuid_hex=UUID, pattern=PATTERN, pattern_offset=0x1000,
                symbol=None, extra_symbols={mangled: 0x1000},
            )
            img = S.parse_macho(path)
        self.assertEqual(S.verify_anchor(qc_anchor, img)['status'], 'pass')
        # Mangled C++ symbol shifted to 0x1004 while pattern stays at hint 0x1000 must fail.
        with tempfile.TemporaryDirectory() as t:
            path = Path(t) / 'QuartzCoreShift'
            make_macho.build_image(
                path, uuid_hex=UUID, pattern=PATTERN, pattern_offset=0x1000,
                symbol=None, extra_symbols={mangled: 0x1004},
            )
            img = S.parse_macho(path)
        self.assertEqual(S.verify_anchor(qc_anchor, img)['status'], 'fail')
        # Even with a matching UUID, a shifted mangled C++ symbol must still fail.
        self.assertEqual(S.verify_anchor(dict(qc_anchor, kind='uuid_symbol_pattern', uuid=UUID), img)['status'], 'fail')
        # Ambiguous C++ overloads at distinct addresses must fail unless symbol_mangled disambiguates.
        overload2 = '__ZN2CA6Render7Updater23add_background_filters_Ei'
        with tempfile.TemporaryDirectory() as t:
            path = Path(t) / 'QuartzCoreOverload'
            make_macho.build_image(
                path, uuid_hex=UUID, pattern=PATTERN, pattern_offset=0x1000,
                symbol=None, extra_symbols={mangled: 0x1000, overload2: 0x1004},
            )
            img = S.parse_macho(path)
        f = S.verify_anchor(qc_anchor, img)
        self.assertEqual(f['status'], 'fail', f)
        self.assertIn('ambiguous', f['detail'])
        self.assertEqual(S.verify_anchor(dict(qc_anchor, symbol_mangled=mangled), img)['status'], 'pass')
        # Without the symbol table entry, symbol_pattern cannot pass on the pattern alone.
        with tempfile.TemporaryDirectory() as t:
            stripped = image(t, symbol=None)
        self.assertEqual(S.verify_anchor(qc_anchor, stripped)['status'], 'unverified')

    def test_objc_parser_bounds_truncation_and_dedup(self):
        inst = anchor(kind='objc_method_offset', pattern_hex=None, uuid=None,
                      symbol='-[Workspace registerApp]', offset_hint=0x1000, offset_hint_hex='0x1000')
        # 1. Truncated method list (claims 4 entries, segment ends after 1) returns unverified, not partial pass.
        with tempfile.TemporaryDirectory() as t:
            img = add_objc_class_metadata(
                image(t, symbol=None), class_name='Workspace',
                instance_methods=[('registerApp', 0x1000)], small=True,
            )
        cl_sec = next(s for s in img['sections'] if s['name'] == '__objc_classlist')
        (cls_vm,) = struct.unpack_from('<Q', img['data'], cl_sec['offset'])
        (_, _, _, _, ro_vm) = struct.unpack_from('<QQQQQ', img['data'], cls_vm)
        (_, _, _, _, _, _, ml_vm) = struct.unpack_from('<IIIIQQQ', img['data'], ro_vm)
        trunc_data = bytearray(img['data'])
        struct.pack_into('<I', trunc_data, ml_vm + 4, 4)    # claim 4 entries; only 1 fits before end
        trunc_img = copy.deepcopy(img)
        trunc_img['data'] = bytes(trunc_data)
        trunc_img['segments'][0]['filesize'] = ml_vm + 8 + 12    # segment ends after 1st entry
        self.assertEqual(S.verify_anchor(inst, trunc_img)['status'], 'unverified')

        # 2. Record extending past segment filesize (even with trailing file bytes) returns unverified.
        seg_img = copy.deepcopy(img)
        seg_img['segments'][0]['filesize'] = ro_vm + 40     # class_ro_t needs 72 bytes, clipped at 40
        self.assertEqual(S.verify_anchor(inst, seg_img)['status'], 'unverified')

        # 3. Repeated class and category references are deduplicated rather than re-walked.
        with tempfile.TemporaryDirectory() as t:
            dup_img = add_objc_class_metadata(
                image(t, symbol=None), class_name='Workspace',
                instance_methods=[('registerApp', 0x1000)],
                category_instance_methods=[('extraInst', 0x1004)],
                small=True,
            )
        dup_data = bytearray(dup_img['data'])
        cl_sec = next(s for s in dup_img['sections'] if s['name'] == '__objc_classlist')
        cat_sec = next(s for s in dup_img['sections'] if s['name'] == '__objc_catlist')
        cl_slot = dup_data[cl_sec['offset']:cl_sec['offset'] + 8]
        cat_slot = dup_data[cat_sec['offset']:cat_sec['offset'] + 8]
        cl_off = len(dup_data)
        dup_data.extend(cl_slot * 200)
        cat_off = len(dup_data)
        dup_data.extend(cat_slot * 200)
        cl_sec['addr'], cl_sec['offset'], cl_sec['size'] = cl_off, cl_off, 200 * 8
        cat_sec['addr'], cat_sec['offset'], cat_sec['size'] = cat_off, cat_off, 200 * 8
        dup_img['data'] = bytes(dup_data)
        dup_img['segments'][0]['filesize'] = len(dup_data)
        dup_img['segments'][0]['vmsize'] = max(dup_img['segments'][0]['vmsize'], len(dup_data))
        seen = []
        scan = S.scan_objc_metadata(dup_img, lambda *m: seen.append(m))
        self.assertIsNone(scan['incomplete'])
        self.assertEqual(scan['stats'], {'classes': 1, 'categories': 1, 'lists': 2, 'methods': 2})
        self.assertEqual(S.verify_anchor(inst, dup_img)['status'], 'pass')

        # 4. Work-cap overflow reports unverified.
        capped = S.scan_objc_metadata(dup_img, lambda *m: None, max_total_methods=1)
        self.assertIsNotNone(capped['incomplete'])
        self.assertIn('cap', capped['incomplete'])

    def test_objc_unsupported_pointer_formats_and_swift_metadata_are_unverified(self):
        inst = anchor(kind='objc_method_offset', pattern_hex=None, uuid=None,
                      symbol='-[Workspace registerApp]', offset_hint=0x1000, offset_hint_hex='0x1000')
        with tempfile.TemporaryDirectory() as t:
            base_img = add_objc_class_metadata(
                image(t, symbol=None), class_name='Workspace',
                instance_methods=[('registerApp', 0x1000)], small=True,
            )
        self.assertEqual(S.verify_anchor(inst, base_img)['status'], 'pass')

        # arm64e subtype is explicitly unsupported -> unverified even when Workspace is present.
        arm64e = copy.deepcopy(base_img)
        arm64e['cpusubtype'] = S.CPU_SUBTYPE_ARM64E
        self.assertEqual(S.verify_anchor(inst, arm64e)['status'], 'unverified')

        # LC_DYLD_CHAINED_FIXUPS format 2 (DYLD_CHAINED_PTR_64 absolute target) -> unverified.
        blob_f2 = (
            struct.pack('<7I', 0, 28, 0, 0, 0, 0, 0)
            + struct.pack('<II', 1, 8)
            + struct.pack('<IHHQIH', 22, 0x4000, 2, 0, 0, 0)
        )
        parsed_f2 = S._parse_chained_fixups(blob_f2, (0, len(blob_f2)))
        self.assertEqual(parsed_f2, {'formats': [2], 'error': None})
        abs_cf = copy.deepcopy(base_img)
        abs_cf['chained_fixups'] = parsed_f2
        self.assertEqual(S.verify_anchor(inst, abs_cf)['status'], 'unverified')
        self.assertIsNotNone(S._parse_chained_fixups(blob_f2[:16], (0, 16))['error'])

        # Supported format 6 (DYLD_CHAINED_PTR_64_OFFSET) decodes rebase pointers, rejects binds.
        f6 = copy.deepcopy(base_img)
        f6['chained_fixups'] = {'formats': [S.DYLD_CHAINED_PTR_64_OFFSET], 'error': None}
        cl_sec = next(s for s in f6['sections'] if s['name'] == '__objc_classlist')
        (cls_vm,) = struct.unpack_from('<Q', f6['data'], cl_sec['offset'])
        f6_data = bytearray(f6['data'])
        struct.pack_into('<Q', f6_data, cl_sec['offset'], cls_vm | (3 << 51))    # format-6 rebase with next=3
        f6['data'] = bytes(f6_data)
        self.assertEqual(S.verify_anchor(inst, f6)['status'], 'pass')
        f6_bind = copy.deepcopy(f6)
        fb_data = bytearray(f6_bind['data'])
        struct.pack_into('<Q', fb_data, cl_sec['offset'], (1 << 63) | 1)         # format-6 external bind
        f6_bind['data'] = bytes(fb_data)
        self.assertEqual(S.verify_anchor(inst, f6_bind)['status'], 'unverified')

        # Helper: append a second __objc_classlist / __objc_catlist entry alongside valid Workspace.
        def with_extra_class_and_verify(mutate_class):
            img = copy.deepcopy(base_img)
            data = bytearray(img['data'])
            pad = (-len(data)) % 8
            data.extend(b'\0' * pad)
            name_off = len(data)
            data.extend(b'Second\0\0')
            ro_off = len(data)
            data.extend(b'\0' * 72)
            struct.pack_into('<IIIIQQQ', data, ro_off, 0, 8, 16, 0, 0, name_off, 0)
            cls_off = len(data)
            data.extend(b'\0' * 40)
            struct.pack_into('<QQQQQ', data, cls_off, 0, 0, 0, 0, ro_off)
            mutate_class(data, cls_off, ro_off)
            sec_off = len(data)
            data.extend(struct.pack('<Q', cls_off))
            img['sections'].append(dict(name='__objc_classlist', segment='__DATA_CONST',
                                        addr=sec_off, size=8, offset=sec_off))
            img['data'] = bytes(data)
            img['segments'][0]['filesize'] = len(data)
            img['segments'][0]['vmsize'] = max(img['segments'][0]['vmsize'], len(data))
            return S.verify_anchor(inst, img)

        # arm64e auth pointer bit on another class -> unverified even though Workspace decoded.
        self.assertEqual(
            with_extra_class_and_verify(lambda d, c, r: struct.pack_into('<Q', d, c + 32, r | (1 << 63)))['status'],
            'unverified',
        )
        # Swift-tagged class (FAST_IS_SWIFT_STABLE = 0x2) -> unverified.
        self.assertEqual(
            with_extra_class_and_verify(lambda d, c, r: struct.pack_into('<Q', d, c + 32, r | 0x2))['status'],
            'unverified',
        )
        # Lazily named Swift class (class_ro_t.name == 0) -> unverified.
        self.assertEqual(
            with_extra_class_and_verify(lambda d, c, r: struct.pack_into('<Q', d, r + 24, 0))['status'],
            'unverified',
        )

        # Unresolved imported category owner (category_t.cls == 0) alongside valid Workspace -> unverified.
        imp_cat = copy.deepcopy(base_img)
        data = bytearray(imp_cat['data'])
        pad = (-len(data)) % 8
        data.extend(b'\0' * pad)
        cat_off = len(data)
        data.extend(b'\0' * 48)    # cls == 0 (unresolved imported owner)
        sec_off = len(data)
        data.extend(struct.pack('<Q', cat_off))
        imp_cat['sections'].append(dict(name='__objc_catlist', segment='__DATA_CONST',
                                        addr=sec_off, size=8, offset=sec_off))
        imp_cat['data'] = bytes(data)
        imp_cat['segments'][0]['filesize'] = len(data)
        imp_cat['segments'][0]['vmsize'] = max(imp_cat['segments'][0]['vmsize'], len(data))
        self.assertEqual(S.verify_anchor(inst, imp_cat)['status'], 'unverified')

        # __objc_catlist2 Swift stubs alongside valid Workspace -> unverified.
        cat2 = copy.deepcopy(base_img)
        cat2['sections'].append(dict(name='__objc_catlist2', segment='__DATA_CONST', addr=0x1000, size=8, offset=0x1000))
        self.assertEqual(S.verify_anchor(inst, cat2)['status'], 'unverified')

    def test_patterns_outside_text_or_unaligned_are_rejected(self):
        with tempfile.TemporaryDirectory() as t:
            img = image(t, symbol=None)
        self.assertEqual(S.verify_anchor(anchor(), img)['status'], 'pass')
        img['sections'][0]['segment'] = '__DATA'
        self.assertEqual(S.verify_anchor(anchor(), img)['status'], 'fail')
        img['sections'][0]['segment'] = '__TEXT'
        img['sections'][0]['size'] += 1
        img['data'] = img['data'][:0x1000] + b'\0' + img['data'][0x1000:]
        self.assertEqual(list(S.find_all(img, PATTERN)), [])

    def test_pattern_bytes_are_little_endian_words(self):
        self.assertEqual(S.pattern_bytes(anchor()), PATTERN)

    def test_no_image_is_unverified_not_pass(self):
        self.assertEqual(S.verify_anchor(anchor(), None)['status'], 'unverified')


class SourceCheck(unittest.TestCase):
    def test_source_must_exist_and_still_name_its_hint(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            (root / 'a.c').write_text('int x;  /* 0x1000 */\nint y;\n')
            self.assertIsNone(S.check_sources(anchor(source='a.c:1'), root))
            self.assertIsNone(S.check_sources(anchor(source='a.c:2'), root))   # nearby hint check
            (root / 'b.c').write_text('int z;\n')
            self.assertEqual(S.check_sources(anchor(source='b.c:1'), root)['status'], 'fail')
            self.assertEqual(S.check_sources(anchor(source='a.c:99'), root)['status'], 'fail')
            self.assertEqual(S.check_sources(anchor(source='missing.c:1'), root)['status'], 'fail')
            self.assertIsNone(S.check_sources(anchor(source=None), root))
            (root / 'distant.c').write_text('0x1000\n' + 'blank\n' * 20)
            self.assertEqual(S.check_sources(anchor(source='distant.c:10'), root)['status'], 'fail')
            self.assertEqual(S.check_sources(anchor(source='../distant.c:1'), root)['status'], 'fail')
            self.assertEqual(S.check_sources(anchor(source=f'{root}/a.c:1'), root)['status'], 'fail')


class Drift(unittest.TestCase):
    AUDIT = {
        'roots': ['.'],
        'code_extensions': ['.py'],
        'ignore_globs': [],
        'version_patterns': ['26\\.5', '23F77'],
        'offset_pattern': '0x[0-9a-fA-F]{5,}',
    }

    def test_digest_is_order_independent_and_line_text_only(self):
        self.assertEqual(S._digest(['a', 'b']), S._digest(['b', 'a']))
        self.assertNotEqual(S._digest(['a']), S._digest(['a', 'b']))

    def test_scan_diff_round_trip(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            (root / 'a.py').write_text('# 26.5\nprint(1)\n')
            d = tiny_descriptor([], self.AUDIT)
            cur = S.scan_tree(d, root)
            self.assertIn('a.py', cur)
            self.assertEqual(cur['a.py']['version']['count'], 1)

            base = {'kind': S.BASELINE_KIND, 'entries': cur}
            r = S.diff_baseline(base, cur)
            self.assertEqual((r['new'], r['changed'], r['stale']), ([], [], []))

            (root / 'a.py').write_text('# 26.5\n# 23F77\n')
            r = S.diff_baseline(base, S.scan_tree(d, root))
            self.assertEqual([x['file'] for x in r['changed']], ['a.py'])

            (root / 'b.py').write_text('# 26.5\n')
            r = S.diff_baseline(base, S.scan_tree(d, root))
            self.assertEqual([x['file'] for x in r['new']], ['b.py'])

            (root / 'a.py').unlink()
            r = S.diff_baseline(base, S.scan_tree(d, root))
            self.assertEqual(r['stale'], ['a.py'])

    def test_offsets_are_a_separate_class(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            (root / 'a.py').write_text('offset = 0x12345;\nother = 0x123456;\n')
            cur = S.scan_tree(tiny_descriptor([], self.AUDIT), root)
            self.assertEqual(cur['a.py']['offset']['count'], 2)
            self.assertNotIn('version', cur['a.py'])

    def test_version_patterns_respect_boundaries(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            (root / 'a.py').write_text('# 126.5 26.55 1.26.5 v26_5x\n# 26.5\n# 26_5\n')
            audit = dict(self.AUDIT, version_patterns=[r'26\.5', '26_5'])
            self.assertEqual(S.scan_tree(tiny_descriptor([], audit), root)['a.py']['version']['count'], 2)

    def test_ignored_paths_are_not_scanned(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            (root / 'tests').mkdir()
            (root / 'tests' / 'a.py').write_text('# 26.5\n')
            audit = dict(self.AUDIT, ignore_globs=['tests/'])
            self.assertEqual(S.scan_tree(tiny_descriptor([], audit), root), {})


class CLI(unittest.TestCase):
    def test_verify_cli_exit_codes(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            img = root / 'TestLib'
            make_macho.build_image(img, uuid_hex=UUID, pattern=PATTERN, pattern_offset=0x1000)
            good = write_descriptor(t, tiny_descriptor([anchor()]))
            self.assertEqual(S.main(['verify', '--descriptor', str(good), '--repo', t,
                                     '--no-check-sources', '--image', 'TestLib=' + str(img)]), 0)
            bad = write_descriptor(t, tiny_descriptor([anchor(uuid='ff' * 16)]))
            self.assertEqual(S.main(['verify', '--descriptor', str(bad), '--repo', t,
                                     '--no-check-sources', '--image', 'TestLib=' + str(img)]), 1)

    def test_audit_cli_write_then_detect_drift(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            (root / 'a.py').write_text('# 26.5\n')
            desc = write_descriptor(t, tiny_descriptor([], Drift.AUDIT))
            base = root / 'baseline.json'
            self.assertEqual(S.main(['audit', '--descriptor', str(desc), '--baseline', str(base),
                                     '--repo', t, '--write']), 0)
            self.assertTrue(base.is_file())
            self.assertEqual(S.main(['audit', '--descriptor', str(desc), '--baseline', str(base),
                                     '--repo', t]), 0)
            (root / 'a.py').write_text('# 26.5\n# 23F77\n')
            self.assertEqual(S.main(['audit', '--descriptor', str(desc), '--baseline', str(base),
                                     '--repo', t]), 1)

    def test_audit_without_baseline_is_could_not_run(self):
        with tempfile.TemporaryDirectory() as t:
            desc = write_descriptor(t, tiny_descriptor([], Drift.AUDIT))
            self.assertEqual(S.main(['audit', '--descriptor', str(desc),
                                     '--baseline', str(Path(t) / 'nope.json'), '--repo', t]), 2)


class ShippedScanner(unittest.TestCase):
    def test_shipped_descriptor_verifies_with_no_images(self):
        # No images supplied: every anchor is unverified, and that is exit 0 (nothing to fail).
        self.assertEqual(S.main(['verify']), 0)
        self.assertEqual(S.main(['verify', '--require-verified']), 1)
        self.assertEqual(S.main(['verify', '--key', '../../bad']), 2)

    def test_shipped_descriptor_sources_all_exist(self):
        for a in RD.patch_anchors():
            self.assertIsNone(S.check_sources(a), a['id'])

    def test_shipped_tree_matches_version_audit_baseline(self):
        d = RD.load_descriptor()
        baseline = S.load_baseline(RUNTIMES / S.BASELINE_NAME)
        self.assertEqual(baseline.get('descriptor'), d['key'])
        r = S.diff_baseline(baseline, S.scan_tree(d, REPO))
        self.assertEqual(
            (r['new'], r['changed']),
            ([], []),
            'version/offset drift against %s: new=%s changed=%s. Is each new number or build name right to have? Then '
            'python3 canon/stack/runtimes/runtime_anchor_scan.py audit --write'
            % (S.BASELINE_NAME, [x['file'] for x in r['new']], [x['file'] for x in r['changed']]),
        )
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(S.main(['audit']), 0)


if __name__ == '__main__':
    unittest.main()