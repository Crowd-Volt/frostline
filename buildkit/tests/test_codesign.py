"""swb/bin/codesign: which entitlements stay, that a signer that fails changes nothing, and what is refused."""
import plistlib
import shutil
import struct
import unittest

import support
from support import universal


def macho(entitlements=True, signed=True):
    """A thin arm64 Mach-O header with __LINKEDIT and LC_CODE_SIGNATURE pointing at a SuperBlob at the end or, unsigned, __LINKEDIT alone."""
    if not signed:
        linkedit = struct.pack('<II16sQQQQIIII', 0x19, 72, b'__LINKEDIT', 0x4000, 0x4000, 0x1000, 0x40, 1, 1, 0, 0)
        return (struct.pack('<IiiIIIII', 0xfeedfacf, 0x0100000c, 0, 6, 1, 72, 0, 0) + linkedit).ljust(0x1040, b'\0')
    slots = [(0, b'\xfa\xde\x0c\x02' + b'\0' * 12)] + ([(5, b'\xfa\xde\x71\x71' + struct.pack('>I', 12) + b'<d/>')] if entitlements else [])
    blob_body, index, at = b'', b'', 12 + 8 * len(slots)
    for t, b in slots:
        index += struct.pack('>II', t, at + len(blob_body)); blob_body += b
    blob = struct.pack('>III', 0xfade0cc0, 12 + len(index) + len(blob_body), len(slots)) + index + blob_body
    linkedit = struct.pack('<II16sQQQQIIII', 0x19, 72, b'__LINKEDIT', 0x4000, 0x4000, 0x1000, 0, 1, 1, 0, 0)
    sizeofcmds = len(linkedit) + 16
    header = struct.pack('<IiiIIIII', 0xfeedfacf, 0x0100000c, 0, 6, 2, sizeofcmds, 0, 0)
    body = header + linkedit + b'CSIG' * 4
    body = body.ljust(0x1000 + 0x40, b'\0')
    dataoff = len(body)
    body = body[:32 + 72] + struct.pack('<IIII', 0x1d, 16, dataoff, len(blob)) + body[32 + 88:]
    data = bytearray(body + blob)
    struct.pack_into('<Q', data, 32 + 48, dataoff + len(blob) - 0x1000)   # __LINKEDIT filesize
    return bytes(data)


class Signer(support.Case):
    def setUp(self):
        super().setUp()
        self.d = self.dir
        self.tools = self.kit()
        self.signer = self.stand_in(self.tools / 'rcodesign/rcodesign')

    def sign(self, *args, code=0):
        return self.run_tool(self.tools / 'swb/bin/codesign', '--force', '--sign', '-', *args, code=code)

    def test_identifier_only_drops_the_old_signature_with_entitlements(self):
        f = self.d / 'App'; f.write_bytes(macho())
        self.sign('--preserve-metadata=identifier', str(f))
        data = f.read_bytes()
        self.assertNotIn(b'\xfa\xde\x0c\xc0', data)
        self.assertEqual(struct.unpack_from('<II', data, 16), (1, 72))
        self.assertEqual(struct.unpack_from('<Q', data, 32 + 48)[0], len(data) - 0x1000)
        self.assertEqual(len(self.said(self.signer)), 1)
        self.assertFalse([one for one in self.d.iterdir() if one.name.startswith('.codesign-')])

    def test_a_failing_or_missing_signer_leaves_the_input_unchanged(self):
        for missing in (False, True):
            self.signer.unlink() if missing else self.stand_in(self.signer, 'sys.exit(3)')
            for kind in ('file', 'bundle'):
                with self.subTest(missing=missing, kind=kind):
                    if kind == 'file':
                        target = exe = self.d / 'App'
                        exe.write_bytes(macho())
                    else:
                        shutil.rmtree(self.d / 'Fail.app', ignore_errors=True)
                        target, exe = self.bundle('Fail.app', macho())
                    self.sign('--preserve-metadata=identifier', target, code=1)
                    self.assertEqual(exe.read_bytes(), macho())
                    self.assertFalse([one for one in self.d.iterdir() if one.name.startswith('.codesign-')])

    def test_bundle_executable_names_cannot_leave_the_bundle(self):
        b, exe = self.bundle('Evil.app', macho())
        (self.d / 'Outside').write_bytes(macho())
        for name in ('../Outside', '/tmp/Outside', 'sub/Evil'):
            with self.subTest(name=name):
                (b / 'Info.plist').write_bytes(plistlib.dumps({'CFBundleExecutable': name}))
                r = self.sign(b, code=1)
                self.assertIn('CFBundleExecutable', r.stderr)
                self.assertEqual((self.d / 'Outside').read_bytes(), macho())
                self.assertEqual(exe.read_bytes(), macho())

    def test_entitlements_preserved_or_given_keep_the_signature(self):
        for args in (['--preserve-metadata=identifier,entitlements'], ['--entitlements', str(self.d / 'e.plist')]):
            with self.subTest(args=args):
                (self.d / 'e.plist').write_text('<plist><dict><key>com.apple.security.app-sandbox</key><true/></dict></plist>')
                f = self.d / 'App'; f.write_bytes(macho())
                self.sign(*args, f)
                self.assertEqual(f.read_bytes(), macho())

    def test_an_empty_entitlements_dictionary_signs_without_entitlements(self):
        (self.d / 'e.plist').write_text('<?xml version="1.0"?><plist version="1.0"><dict/></plist>')
        f = self.d / 'App'; f.write_bytes(macho())
        self.sign('--entitlements', str(self.d / 'e.plist'), str(f))
        self.assertNotIn(b'\xfa\xde\x0c\xc0', f.read_bytes())
        self.assertNotIn('--entitlements-xml-file', self.said(self.signer)[0])

    def test_signature_without_entitlements_is_left_to_rcodesign(self):
        f = self.d / 'App'; f.write_bytes(macho(entitlements=False))
        self.sign(f)
        self.assertEqual(f.read_bytes(), macho(entitlements=False))

    def bundle(self, name, binary, info=True):
        b = self.d / name; b.mkdir(parents=True)
        exe = name.split('/')[-1].rsplit('.', 1)[0]
        (b / exe).write_bytes(binary)
        if info:
            (b / 'Info.plist').write_bytes(plistlib.dumps({'CFBundleExecutable': exe}))
        return b, b / exe

    def test_unsigned_universal_framework_is_signed_untouched(self):
        b, exe = self.bundle('Foo.framework', universal(macho(entitlements=False, signed=False), macho(entitlements=False, signed=False)))
        before = exe.read_bytes()
        self.sign('--timestamp=none', '--generate-entitlement-der', str(b))
        self.assertEqual(exe.read_bytes(), before)

    def test_java_class_files_are_not_mach_o(self):
        b, exe = self.bundle('App.app', macho(entitlements=False))
        (b / 'Main.class').write_bytes(b'\xca\xfe\xba\xbe\x00\x00\x00\x34' + b'\0' * 40)
        self.sign(str(b))
        self.assertEqual((b / 'Main.class').read_bytes()[:8], b'\xca\xfe\xba\xbe\x00\x00\x00\x34')

    def test_universal_with_one_entitled_slice_drops_only_that_signature(self):
        signed, plain = macho(), macho(entitlements=False)
        b, exe = self.bundle('App.app', universal(signed, plain))
        self.sign('--preserve-metadata=identifier', str(b))
        data = exe.read_bytes()
        (o1, n1), (o2, n2) = [struct.unpack_from('>II', data, 8 + 20 * k + 8) for k in range(2)]
        self.assertEqual(struct.unpack_from('<I', data, o1 + 16)[0], 1)
        self.assertLess(n1, len(signed))
        self.assertEqual(data[o2:o2 + n2], plain)

    def test_nested_code_keeps_its_entitlements(self):
        b, exe = self.bundle('App.app', macho())
        _, appex = self.bundle('App.app/PlugIns/Share.appex', macho())
        self.sign(str(b))
        self.assertNotIn(b'\xfa\xde\x0c\xc0', exe.read_bytes())
        self.assertEqual(appex.read_bytes(), macho())

    def test_the_debug_symbols_of_a_test_bundle_are_not_signed(self):
        b, _ = self.bundle('App.app', macho())
        self.sign(str(b))
        words = self.said(self.signer)[-1]
        self.assertEqual(words[words.index('--exclude') + 1], '**/*.dSYM/**')

    def test_what_it_does_not_know_it_refuses(self):
        target = self.d / 'App'
        target.write_bytes(macho())
        front = self.tools / 'swb/bin/codesign'
        for words in (['--sign', '-', target], ['--force', '--sign', 'Apple Development', target], ['--force', '--sign', '-'], ['--force', '--sign', '-', '--verify', target],
                      ['--force', '--sign', '-', '--entitlements', self.d / 'none', target], ['--force', '--sign', '-', '--preserve-metadata=runtime', target]):
            with self.subTest(words=words):
                self.assertIn('codesign: error', self.run_tool(front, *words, code=1).stderr)
        self.assertEqual((target.read_bytes(), self.said(self.signer)), (macho(), []))

    def test_a_framework_that_holds_a_static_library_is_not_signed(self):
        self.file('Kit.framework/Kit', b'!<arch>\n')
        self.assertIn('static framework', self.sign(self.d / 'Kit.framework').stderr)
        self.assertEqual(self.said(self.signer), [])


if __name__ == '__main__':
    unittest.main()
