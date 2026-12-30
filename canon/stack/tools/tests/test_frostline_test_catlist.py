#!/usr/bin/env python3
"""lab 4 L4-0185: `_test_binary` (what `frostline test --list` reads) takes a test class's methods from __objc_catlist too (Swift extension tests).

  python3 canon/stack/tools/tests/test_frostline_test_catlist.py     (exit 0 = pass, < 1 s)

Builds a minimal 64-bit Mach-O in memory: one __DATA segment (fileoff 0) holding __objc_classlist and
__objc_catlist, one XCTestCase subclass whose superclass is bound to _OBJC_CLASS_$_XCTestCase, a category of the
class declaring test methods in an extension, and two categories that must NOT contribute (a non-test method, and
a category attached to an external class). `_test_binary` must list only the test* methods of the class and its
extension category.
"""
import struct
import sys, types, tempfile   # noqa: E402
from pathlib import Path
sys.modules.setdefault('frostline_config', types.SimpleNamespace(resolve=lambda export=True: types.SimpleNamespace(apps=Path(tempfile.gettempdir()))))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import frostline_test as ft   # noqa: E402

BASE = 0x100000000
LC_SEGMENT_64 = 0x19
LC_DYLD_INFO = 0x22
NSECT = 2
HEADER = 32 + (72 + NSECT * 80) + (8 + 40)   # header + one segment command (2 sections) + one dyld_info command


def _uleb(n):
    out = bytearray()
    while True:
        b = n & 0x7f
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _macho(types: dict[str, str] | None = None, own_suite: str = '', parent: str = 'XCTestCase', twin: bool = False) -> bytes:
    """twin: a class of the same name in another Swift module, with one method that the first has too.
    types: the type encoding of a method by its selector; own_suite: a class method of the class (in its metaclass).
    Assemble header (file 0..HEADER) + content (file HEADER..); content offset o has vmaddr BASE+HEADER+o.

    The superclass pointer (class_t + 8) and the external category's cls (category_t + 8) are bound via
    LC_DYLD_INFO to _OBJC_CLASS_$_XCTestCase and _OBJC_CLASS_$_ExternalThing; every other pointer is a raw
    load address (the image has no chained fixups, so _MachO.ptr returns the stored value)."""
    buf = bytearray()
    labels = {}

    def rsv(label, n):
        o = (len(buf) + 7) & ~7
        buf.extend(b'\0' * ((o - len(buf)) + n))
        if label:
            labels[label] = o
        return o

    def cstr(label, s):
        o = len(buf)
        buf.extend(s.encode() + b'\0')
        labels[label] = o
        return o

    def vm(o):
        return BASE + HEADER + o

    def method_list(label, sels):
        o = rsv(label, 8 + 24 * len(sels))
        struct.pack_into('<II', buf, o, 24, len(sels))   # entsize_and_flags 24 (non-relative), count
        for k, s in enumerate(sels):
            struct.pack_into('<Q', buf, o + 8 + 24 * k, vm(sel_off[s]))   # method_t.name
            if types and s in types:
                struct.pack_into('<Q', buf, o + 16 + 24 * k, vm(type_off[s]))   # method_t.types
        return o

    name = cstr('n', 'MyTests')
    sel_off = {s: cstr('s.' + s, s) for s in
               ('helperInline', 'testInline', 'testExtension', 'helperExtension', 'testAnotherExtension',
                'testExternalShouldNotAppear')}
    type_off = {s: cstr('t.' + s, t) for s, t in (types or {}).items()}
    if own_suite:
        sel_off[own_suite] = cstr('s.' + own_suite, own_suite)
        meta_ro, meta = rsv('mro', 40), rsv('meta', 40)
        meta_ml = method_list('ml.m', [own_suite])
    ro = rsv('ro', 40)                       # class_ro_t: name @+24, baseMethods @+32
    cls = rsv('cls', 40)                     # class_t: super @+8, bits/data @+32
    base_ml = method_list('ml.b', ['helperInline', 'testInline'])
    cat1_ml = method_list('ml.1', ['testExtension', 'helperExtension'])
    cat2_ml = method_list('ml.2', ['testAnotherExtension'])
    cat3_ml = method_list('ml.3', ['testExternalShouldNotAppear'])
    cat1 = rsv('c1', 24)                     # category_t: name @+0, cls @+8, instanceMethods @+16
    cat2 = rsv('c2', 24)
    cat3 = rsv('c3', 24)
    if twin:
        name2, ro2, cls2 = cstr('n2', '_TtC5Other7MyTests'), rsv('ro2', 40), rsv('cls2', 40)
        ml2 = method_list('ml.t', ['testInline'])
    classlist = rsv('cl', 16 if twin else 8)
    catlist = rsv('ctl', 24)

    # dyld bind opcodes: SET_SYMBOL_TRAILING_FLAGS_IMM + inline name + SET_SEGMENT_AND_OFFSET_ULEB(seg 0) + DO_BIND
    bind = (b'\x40' + b'_OBJC_CLASS_$_' + parent.encode() + b'\0' + b'\x70' + _uleb(HEADER + cls + 8) + b'\x90' +
            b'\x40' + b'_OBJC_CLASS_$_ExternalThing\0' + b'\x70' + _uleb(HEADER + cat3 + 8) + b'\x90')
    if twin:
        bind += b'\x40' + b'_OBJC_CLASS_$_XCTestCase\0' + b'\x70' + _uleb(HEADER + cls2 + 8) + b'\x90'
    bind += b'\x00'
    bind_off = rsv('bind', len(bind))
    buf[bind_off:bind_off + len(bind)] = bind

    if own_suite:
        struct.pack_into('<Q', buf, meta_ro + 32, vm(meta_ml))
        struct.pack_into('<Q', buf, meta + 32, vm(meta_ro))
        struct.pack_into('<Q', buf, cls, vm(meta))             # class_t.isa
    struct.pack_into('<Q', buf, ro + 24, vm(name))
    struct.pack_into('<Q', buf, ro + 32, vm(base_ml))
    struct.pack_into('<Q', buf, cls + 8, 0)                        # bound -> _OBJC_CLASS_$_XCTestCase
    struct.pack_into('<Q', buf, cls + 32, vm(ro))
    struct.pack_into('<QQQ', buf, cat1, vm(name), vm(cls), vm(cat1_ml))
    struct.pack_into('<QQQ', buf, cat2, vm(name), vm(cls), vm(cat2_ml))
    struct.pack_into('<QQQ', buf, cat3, vm(name), 0, vm(cat3_ml))  # cls bound -> _OBJC_CLASS_$_ExternalThing
    struct.pack_into('<Q', buf, classlist, vm(cls))
    if twin:
        struct.pack_into('<Q', buf, classlist + 8, vm(cls2))
        struct.pack_into('<QQ', buf, ro2 + 24, vm(name2), vm(ml2))
        struct.pack_into('<Q', buf, cls2 + 32, vm(ro2))
    struct.pack_into('<QQQ', buf, catlist, vm(cat1), vm(cat2), vm(cat3))

    # header + load commands
    cmds = (72 + NSECT * 80) + (8 + 40)
    total = HEADER + len(buf)
    out = bytearray(total)
    out[HEADER:HEADER + len(buf)] = buf
    struct.pack_into('<IIIIIIII', out, 0, 0xfeedfacf, 0x0100000c, 0, 8, 2, cmds, 0, 0)
    c = 32
    struct.pack_into('<II', out, c, LC_SEGMENT_64, 72 + NSECT * 80)
    out[c + 8:c + 24] = b'__DATA\0' + b'\0' * 9
    struct.pack_into('<QQQQ', out, c + 24, BASE, total, 0, total)
    struct.pack_into('<IIII', out, c + 56, 7, 7, NSECT, 0)

    def sect(si, sname, fo):
        so = c + 72 + si * 80
        out[so:so + 16] = sname.encode() + b'\0' * (16 - len(sname))
        out[so + 16:so + 32] = b'__DATA\0' + b'\0' * 9
        struct.pack_into('<QQ', out, so + 32, vm(fo), (16 if twin else 8) if si == 0 else 24)
        struct.pack_into('<I', out, so + 48, HEADER + fo)

    sect(0, '__objc_classlist', classlist)
    sect(1, '__objc_catlist', catlist)
    d = 32 + (72 + NSECT * 80)
    struct.pack_into('<II', out, d, LC_DYLD_INFO, 48)
    struct.pack_into('<IIIIIIIIII', out, d + 8, 0, 0, HEADER + bind_off, len(bind), 0, 0, 0, 0, 0, 0)
    return bytes(out)


raw = _macho()
found = ft._test_binary(raw)[0]
assert found == {'MyTests': ['testAnotherExtension', 'testExtension', 'testInline']}, found
print('ok: category-declared test methods are listed, non-test and external-category methods are not (%d bytes)' % len(raw))

# XCTest takes a method that returns nothing: a property that is called testExtension is no test
typed = ft._test_binary(_macho(types={'testInline': 'v16@0:8', 'testExtension': '@16@0:8'}))[0]
assert typed == {'MyTests': ['testAnotherExtension', 'testInline']}, typed
for method, chosen in (('defaultTestSuite', {'MyTests'}), ('testInvocations', {'MyTests'}), ('setUp', set())):
    kinds = ft.ClassKinds()
    ft._test_binary(_macho(own_suite=method), kinds)
    assert kinds.own == chosen, (method, kinds.own)
print('ok: a property is no test, and a class that chooses its own tests is named')
for made, chosen in ((_macho(), set()), (_macho(own_suite='defaultTestSuite'), {'MyTests'}), (_macho(parent='SharedTestCase'), {'MyTests'}),
                     (_macho(parent='NSObject'), set())):
    kinds = ft.ClassKinds()
    ft._test_binary(made, kinds)
    assert kinds.open_ended == chosen, kinds.open_ended
print('ok: the classes whose tests only a run can say are told apart')
kinds = ft.ClassKinds()
both = ft._test_binary(_macho(twin=True), kinds)[0]
assert both == {'MyTests': ['testAnotherExtension', 'testExtension', 'testInline', 'testInline']} and kinds.same_name == {'MyTests'}, (both, kinds.same_name)
print('ok: two classes of one name keep the tests of both')


def assert_malformed(data: bytes) -> None:
    try:
        ft._test_binary(data)
    except ft.TestProductError:
        return
    raise AssertionError('malformed Mach-O was accepted')


def test_binary_with_commands(*commands: bytes) -> bytes:
    table = b''.join(commands)
    return struct.pack('<IIIIIIII', 0xfeedfacf, 0x0100000c, 0, 8, len(commands), len(table), 0, 0) + table


assert_malformed(test_binary_with_commands(struct.pack('<II', 0, 0)))
assert_malformed(struct.pack('>II', 0xcafebabe, 65) + bytes(32))
for bind in (b'\x40unterminated', b'\xc0\xff\xff\x7f\x00'):
    command = struct.pack('<IIIIIIIIIIII', 0x22, 48, 0, 0, 80, len(bind), 0, 0, 0, 0, 0, 0)
    assert_malformed(test_binary_with_commands(command) + bind)
bad_section = bytearray(raw)
struct.pack_into('<Q', bad_section, 32 + 72 + 40, 0xfffffffffffff000)
assert_malformed(bytes(bad_section))


fixup = struct.pack('<IIIIIII', 0, 28, 32, 40, 100, 1, 0) + bytes(12)
fixup_command = struct.pack('<IIII', 0x80000034, 16, 48, len(fixup))
assert_malformed(test_binary_with_commands(fixup_command) + fixup)
bad_method = bytearray(raw)
# The valid fixture has an absolute method list with a single selector.
entry_offset = bad_method.index(struct.pack('<II', 24, 1), 320)
struct.pack_into('<I', bad_method, entry_offset, 0)
assert_malformed(bytes(bad_method))


def fuzz_macho(seed: bytes) -> None:
    """Exercise the parser and Objective-C walker with reproducible mutations."""
    import random

    rng = random.Random(1437)
    for _ in range(2000):
        sample = bytearray(seed[:rng.randrange(len(seed) + 1)])
        for _ in range(min(len(sample), rng.randrange(1, 10))):
            sample[rng.randrange(len(sample))] = rng.randrange(256)
        try:
            ft._test_binary(bytes(sample))
        except ft.TestProductError:
            continue


fuzz_macho(raw)
