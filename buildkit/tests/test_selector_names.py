"""A static library that only an object file asks for, whose code sends selectors that no other file of the link names: ld64.lld up to 23.1 needs
those names before it loads the library (swb/selector_names.py). The object files here are written by the test, and the linker is a stand-in."""
import os
import struct
import sys
from unittest.mock import patch

from support import ROOT, Case, unittest

sys.path.insert(0, str(ROOT / 'swb'))
import selector_names as s                  # noqa: E402

ARM64, X86 = s.CPU['arm64'], 0x1000007


def obj(*asks, sends=(), cpu=ARM64):
    """an object file that asks for ('-framework', X) or ('-lx',) and sends these selectors: undefined symbols, as a compiler leaves them"""
    table, symbols, commands = bytearray(b'\0'), b'', b''
    for name in sends:
        symbols += struct.pack('<IBBHQ', len(table), 1, 0, 0, 0); table += b'_objc_msgSend$' + name.encode() + b'\0'
    for ask in asks:
        words = b''.join(word.encode() + b'\0' for word in ask); words += b'\0' * (-len(words) % 8 + 4)
        commands += struct.pack('<III', 0x2d, 12 + len(words), len(ask)) + words
    at = 32 + 24 + len(commands)
    return (struct.pack('<IIIIIIII', 0xfeedfacf, cpu, 0, 1, 1 + len(asks), 24 + len(commands), 0, 0) + commands
            + struct.pack('<IIIIII', 2, 24, at, len(sends), at + len(symbols), len(table)) + symbols + bytes(table))


def lib(*members):
    """a static library, with names as both kinds of ar write them"""
    out = b'!<arch>\n'
    for k, member in enumerate(members):
        name = b'a_long_name_of_a_member.o\0\0\0' if k % 2 else b''
        head = (b'#1/%d' % len(name) if name else b'm.o/').ljust(16) + b'0'.ljust(12) + b'0'.ljust(6) * 2 + b'644'.ljust(8) + str(len(name) + len(member)).encode().ljust(10) + b'`\n'
        out += head + name + member + b'\n' * ((len(name) + len(member)) & 1)
    return out


def fat(wide=False, **parts):
    at, head, body = 4096, struct.pack('>II', 0xcafebabe + wide, len(parts)), b''
    for name, part in parts.items():
        head += struct.pack('>IIQQII' if wide else '>IIIII', {'arm64': ARM64, 'x86': X86}[name], 0, at + len(body), len(part), 12, *[0] * wide); body += part.ljust(-(-len(part) // 16384) * 16384, b'\0')
    return head.ljust(at, b'\0') + body


DYLIB = struct.pack('<IIIIIIII', 0xfeedfacf, ARM64, 0, 6, 0, 0, 0, 0) + b'\0_objc_msgSend$notMine\0'


class Link(Case):
    def setUp(self):
        super().setUp()
        self.root = self.dir

    def put(self, name, text):
        return str(self.file(name, text))

    def framework(self, name, text, folder='F'):
        return self.put('%s/%s.framework/%s' % (folder, name, name), text)


class Unknown(Link):
    def names(self, *args, arch='arm64'):
        return [name.decode() for name in s.unknown_to_lld(['-arch', arch, '-F' + str(self.root / 'F'), '-L', str(self.root / 'L'), *map(str, args)])]

    def test_a_library_that_only_an_object_asks_for(self):
        self.framework('Lib', lib(obj(sends=['one', 'set:to:']), obj(sends=['two']))); self.put('L/libplain.a', lib(obj(sends=['three'])))
        main = self.put('main.o', obj(('-framework', 'UIKit'), ('-framework', 'Lib'), ('-lplain',)))
        self.assertEqual(self.names(main), ['_objc_msgSend$one', '_objc_msgSend$set:to:', '_objc_msgSend$three', '_objc_msgSend$two'])
        self.assertEqual(self.names(main, '-weak_framework', 'Lib', '-weak-lplain'), [])
        self.assertEqual(self.names(main, self.root / 'F/Lib.framework/Lib', '-force_load', self.root / 'L/libplain.a'), [])
        self.assertEqual(self.names(main, arch='x86_64'), [])
        # named on the command it is loaded in time, but a member that only a late library needs is not
        self.put('L/libquiet.a', lib(obj(('-framework', 'UIKit')))); quiet = self.put('quiet.o', obj(('-lquiet',))); mine = ['_objc_msgSend$one', '_objc_msgSend$set:to:', '_objc_msgSend$two']
        self.assertEqual(self.names(main, '-framework', 'Lib'), sorted([*mine, '_objc_msgSend$three']))
        for named in ['-framework', 'Lib'], [self.root / 'F/Lib.framework/Lib'], ['-force_load', self.root / 'F/Lib.framework/Lib']: self.assertEqual(self.names(quiet, *named), mine)
        self.assertEqual(self.names(quiet, self.put('sends.o', obj(sends=['mine']))), [])       # an object file is always loaded in time
        with patch.object(s, 'asked', side_effect=AssertionError('an object file was read')):      # as in most links: nothing in the folders can come late
            self.assertEqual(self.names(main, '-weak_framework', 'Lib', '-weak-lplain', '-lquiet'), [])
            for name in 'swiftCxx', 'swiftCxxStdlib': self.put('C/lib%s.a' % name, lib(obj()))         # the compiler's own folder, in every link
            self.assertEqual(self.names(main, '-weak_framework', 'Lib', '-weak-lplain', '-lquiet', '-L' + str(self.root / 'C')), [])

    def test_a_library_that_nobody_asks_for_and_what_is_no_static_library(self):
        self.framework('Unused', lib(obj(sends=['one']))); self.framework('Dynamic', DYLIB); self.framework('Both', fat(arm64=DYLIB, x86=DYLIB)); self.framework('Old', fat(x86=lib(obj(sends=['x'], cpu=X86))))
        self.assertEqual(self.names(self.put('main.o', obj(('-framework', 'Dynamic'), ('-framework', 'Both'), ('-framework', 'Old'), ('-framework', 'Missing')))), [])

    def test_a_universal_one_and_a_framework_that_is_one_object(self):
        self.framework('One', obj(sends=['one']))
        main = self.put('main.o', obj(('-framework', 'Fat')))
        for wide in False, True:
            self.framework('Fat', fat(wide, x86=lib(obj(cpu=X86)), arm64=lib(obj(('-framework', 'One')), obj(sends=['two']))))
            self.assertEqual(self.names(main), ['_objc_msgSend$one', '_objc_msgSend$two'])
        self.assertEqual(len(s.slices(struct.pack('>II', 0xcafebabe, 1 << 31) + struct.pack('>IIIII', ARM64, 0, 0, 0, 0) * 40, ARM64)), 16)       # no universal file has more

    def test_a_library_asks_for_another(self):
        self.framework('Second', lib(obj(sends=['late']))); first = lib(obj(), obj(('-framework', 'Second')))
        self.framework('First', first); self.put('L/libnamed.a', first); prelink = self.put('Package.o', lib(b'odd', b'', obj(('-framework', 'Second'))))
        self.put('L/libround.a', lib(obj(('-lround',), ('-framework', 'First'))))
        for way in ([self.put('main.o', obj(('-framework', 'First')))], ['-lnamed'], ['-force_load', prelink], [prelink], [self.put('other.o', obj(('-lround',)))]):
            self.assertEqual(self.names(*way), ['_objc_msgSend$late'], way)

    def test_the_first_folder_that_has_it_counts(self):
        self.framework('Lib', DYLIB, 'E'); self.framework('Lib', lib(obj(sends=['one']))); self.put('L/libx.a', lib(obj(sends=['x']))); self.put('L/libx.tbd', b'--- !tapi-tbd\n')
        self.put('L/liby.a', lib(obj(sends=['y']))); self.put('L/liby.dylib', DYLIB); main = self.put('main.o', obj(('-framework', 'Lib'), ('-lx',), ('-ly',)))
        self.assertEqual(self.names(main), ['_objc_msgSend$one'])
        self.assertEqual(s.unknown_to_lld(['-arch', 'arm64', '-F', str(self.root / 'E'), '-F', str(self.root / 'F'), main]), [])
        self.assertEqual(s.unknown_to_lld(['-arch', 'arm64', '-syslibroot', str(self.root), '-F', str(self.root / 'F'), main]), [])      # the SDK's own folders

    def test_a_list_of_files_and_files_that_are_cut_off(self):
        self.framework('Lib', lib(obj(sends=['one']))); self.framework('Cut', fat(arm64=lib(obj(sends=['x'])))[:14]); self.put('objects/main.o', obj(('-framework', 'Lib'))); whole = obj(('-framework', 'UIKit'), ('-framework', 'Foundation'))
        for k, cut in enumerate((3, 20, 40, 110, 130, 150)): self.put('objects/cut%d.o' % k, whole[:cut])
        self.put('objects/lib.o', lib(whole)[:90]); self.put('objects/empty.o', b''); self.put('objects/zero.o', struct.pack('<IIIIIIII', 0xfeedfacf, ARM64, 0, 1, 1 << 31, 0, 0, 0))
        member = lambda size: b'!<arch>\n' + b'm.o/'.ljust(48) + size.ljust(10) + b'`\n' + bytes(200)       # neither these nor many commands of no size may keep the look from its end
        for size in b'-60', b'-61', b'999999999', b'x': self.put('objects/size%s.o' % size.decode(), member(size))
        self.put('objects/commands.o', struct.pack('<IIIIIIII', 0xfeedfacf, ARM64, 0, 1, 1 << 31, 0, 0, 0) + bytes(4096))
        files = '\n'.join(sorted(os.listdir(self.root / 'objects')) + ['not there.o'])
        self.assertEqual(self.names('-filelist', '%s,%s' % (self.put('list', files.encode()), self.root / 'objects'), '-framework', 'Cut'), ['_objc_msgSend$one'])
        self.assertEqual(self.names('-filelist', self.root / 'no list'), [])


class Front(Link):
    """swb/bin/ld64 with this look"""

    def setUp(self):
        super().setUp()
        self.tool = self.kit() / 'swb/bin/ld64'
        self.lld = self.stand_in(self.dir / 'kit/llvm23/bin/ld64.lld')
        self.framework('Lib', lib(obj(sends=['one'])))
        self.main = self.put('main.o', obj(('-framework', 'Lib')))

    def link(self, *files, more=()):
        """What the linker is given"""
        self.run_tool(sys.executable, self.tool, '-arch', 'arm64', '-F' + str(self.root / 'F'), '-object_path_lto', self.root / 'obj/App_lto.o', *files, '-o', self.root / 'App', *more)
        return self.said(self.lld)[-1]

    def test_one_more_object_beside_the_links_own_files(self):
        given = self.link(self.main)
        self.assertEqual((given[-1].endswith('.o'), os.path.dirname(given[-1])), (True, str(self.root / 'obj')))
        self.assertNotIn(str(self.root / 'F/Lib.framework/Lib'), given, '-ObjC would load all of it')
        with open(given[-1], 'rb') as made:
            self.assertEqual(made.read(), s.object_file([b'_objc_msgSend$one']))

    def test_a_link_without_a_late_library_is_the_command_it_was(self):
        self.assertEqual(self.link(self.main, more=('-framework', 'Lib')).count(self.main), 1)
        self.assertEqual([word for word in self.link(self.main, more=('-framework', 'Lib')) if word.endswith('.o')], [str(self.root / 'obj/App_lto.o'), self.main])


if __name__ == '__main__':
    unittest.main()
