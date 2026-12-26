"""swb/bin/mach-strip: what llvm-strip would spoil, and the commands it does not know; swb/bin/bitcode_strip."""
import hashlib
import struct
import sys
import unittest

import support
from support import universal
from test_ipa import GROUP, program

sys.path.insert(0, str(support.ROOT / 'swb'))
import linkedit  # noqa: E402

PAGE = 0x4000


def segment(name, at, size, sections=()):
    body = b''.join(struct.pack('<16s16sQQIIIIIIII', one, name, at, 8, at, 3, 0, 0, 0, 0, 0, 0) for one in sections)
    return struct.pack('<II16sQQQQIIII', 0x19, 72 + len(body), name, at, PAGE, at, size, 5, 5, len(sections), 0) + body


def library(text=(), stab=False):
    """A linked library: __TEXT with the sections TEXT, __DATA_CONST with one section, __LINKEDIT with one symbol"""
    symbol = struct.pack('<IBBHQ', 1, 0x64 if stab else 0x01, 0, 0, 0)
    commands = [segment(b'__TEXT', 0, PAGE, text), segment(b'__DATA_CONST', PAGE, PAGE, (b'__objc_imageinfo',)), segment(b'__LINKEDIT', 2 * PAGE, 24),
                struct.pack('<IIIIII', 2, 24, 2 * PAGE, 1, 2 * PAGE + 16, 8)]
    return support.macho(6, b''.join(commands), len(commands)).ljust(PAGE, b'\0') + struct.pack('<II', 0, 0x40).ljust(PAGE, b'\0') + symbol + b'\0_name\0\0'


def loose(pointers=3, signed=False):
    """A library as llvm-strip 18 writes it: one symbol, the numbers of POINTERS symbols with four bytes each, and right behind them the names"""
    names, size = PAGE + 16 + 4 * pointers, 16 + 4 * pointers + 8
    at = names + 8 + -(names + 8) % 16
    pages = at // 4096 + (at % 4096 > 0)
    directory = struct.pack('>9I4B', 0xfade0c02, 44 + 32 * pages, 0, 0, 44, 0, 0, pages, at, 32, 2, 0, 12).ljust(44, b'\0') + bytes(32 * pages)
    signature = struct.pack('>5I', 0xfade0cc0, 20 + len(directory), 1, 0, 20) + directory if signed else b''
    commands = [segment(b'__TEXT', 0, PAGE, (b'__text',)), segment(b'__LINKEDIT', PAGE, at - PAGE + len(signature) if signed else size), struct.pack('<6I', 2, 24, PAGE, 1, names, 8)]
    commands += [struct.pack('<4I', 0x1d, 16, at, len(signature))] * signed
    data = support.macho(6, b''.join(commands), len(commands)).ljust(PAGE, b'\0') + struct.pack('<IBBHQ', 1, 1, 0, 0, 0) + struct.pack('<I', 0) * pointers + b'\0_name\0\0'
    return data.ljust(at, b'\0') + signature if signed else data


class Names(support.Case):
    """swb/linkedit.py: the names of the symbols begin at a multiple of eight afterwards, and everything else says so"""
    def names(self, data):
        at = 32 + 152 + 72
        place, size = struct.unpack_from('<II', data, at + 16)
        return place % 8, data[place:place + size], struct.unpack_from('<Q', data, 32 + 152 + 48)[0]

    def test_they_move_only_when_they_must(self):
        self.assertIs(linkedit.aligned(even := loose(pointers=4)), even)
        made = linkedit.aligned(loose())
        self.assertEqual((self.names(made), len(made) - len(loose())), ((0, b'\0_name\0\0', 16 + 12 + 4 + 8), 4))
        self.assertEqual(made[PAGE:PAGE + 28], loose()[PAGE:PAGE + 28])                  # the symbols and the pointers' numbers stay
        self.assertEqual(linkedit.aligned(b'no program'), b'no program')
        self.assertEqual(linkedit.aligned(library()), library())

    def test_the_sums_of_a_signature_are_right_afterwards(self):
        before = loose(signed=True)
        made = linkedit.aligned(before)
        self.assertEqual((self.names(made)[:2], len(made)), ((0, b'\0_name\0\0'), len(before)))
        at = struct.unpack_from('<I', made, 32 + 152 + 72 + 24 + 8)[0]
        sums = made[at + 20 + 44:]
        self.assertEqual([sums[number * 32:number * 32 + 32] for number in range(len(sums) // 32)], [hashlib.sha256(made[start:min(start + 4096, at)]).digest() for start in range(0, at, 4096)])

    def test_each_part_of_a_universal_file(self):
        made = linkedit.aligned(universal(loose(), loose(pointers=4), loose()))
        self.assertEqual([self.names(made[at:at + size])[:2] for _, _, at, size in linkedit_parts(made)], [(0, b'\0_name\0\0')] * 3)
        self.assertEqual([at % PAGE for _, _, at, _ in linkedit_parts(made)], [0, 0, 0])

    def test_a_file_without_room_is_said(self):
        with self.assertRaisesRegex(ValueError, 'no room'):
            linkedit.aligned(loose() + b'something behind')

    def test_strip_and_install_name_tool_mend_what_llvm_wrote(self):
        tools = self.kit()
        for front, tool, words in (('mach-strip', 'llvm-strip', ('-S',)), ('install_name_tool', 'llvm-install-name-tool', ('-id', '@rpath/Own'))):
            said, path = self.stand_in(tools / 'llvm18/bin' / tool), self.file('Library', loose())
            path.chmod(0o755)
            self.run_tool(tools / 'swb/bin' / front, *words, path)
            self.assertEqual((path.read_bytes(), path.stat().st_mode & 0o777, len(self.said(said))), (linkedit.aligned(loose()), 0o755, 1))
        self.stand_in(tools / 'llvm18/bin/llvm-install-name-tool', 'sys.exit(3)')
        self.run_tool(tools / 'swb/bin/install_name_tool', '-id', 'x', self.file('Library', loose()), code=3)
        self.assertEqual(path.read_bytes(), loose())
        for name, front in (('strip', 'mach-strip'), ('install_name_tool', 'install_name_tool')):            # what the scripts of a project ask for
            self.assertEqual(self.run_tool(tools / 'swb/bin/xcrun', '--find', name).stdout.strip(), str(tools / 'swb/bin' / front))


def linkedit_parts(data):
    return [struct.unpack_from('>iiII', data, 8 + number * 20) for number in range(struct.unpack_from('>I', data, 4)[0])]


class Strip(support.Case):
    def setUp(self):
        super().setUp()
        tools = self.kit()
        self.tool, self.front = self.stand_in(tools / 'llvm18/bin/llvm-strip'), tools / 'swb/bin/mach-strip'

    def strip(self, data, *options):
        path = self.file('Library', data)
        path.chmod(0o750)
        before = len(self.said(self.tool))
        done = self.run_tool(self.front, *options, path)
        return path.read_bytes(), len(self.said(self.tool)) > before, done.stderr

    def test_a_library_without_code_stays_as_it_was_linked(self):
        for name, data in (('thin', library()), ('universal', universal(library((b'__text',)), library()))):
            for options in (('-D', '-S', '-T'), ('-D', '-x'), ('-D',)):
                with self.subTest(name=name, options=options):
                    self.assertEqual(self.strip(data, *options), (data, False, ''))
        out = self.dir / 'Out'
        self.strip(library(), '-S', '-o', out)
        self.assertEqual((out.read_bytes(), out.stat().st_mode & 0o777), (library(), 0o750))

    def test_debug_symbols_that_stay_are_said(self):
        after, ran, said = self.strip(library(stab=True), '-D', '-S')
        self.assertEqual((after, ran), (library(stab=True), False))
        self.assertIn('debug symbols stay', said)

    def test_a_library_with_code_is_stripped(self):
        self.assertTrue(self.strip(library((b'__text',)), '-D', '-S')[1])
        self.assertTrue(self.strip(universal(library((b'__text',))), '-D', '-S')[1])
        self.assertEqual((self.dir / 'Library').stat().st_mode & 0o777, 0o750)

    def test_a_static_library_loses_its_debug_entries_alone(self):
        data = support.archive({'One.o': support.macho()})
        self.assertEqual(self.strip(data, '-D', '-S', '-T'), (data, True, ''))
        self.assertEqual(self.said(self.tool)[-1][:-1], ['-S'], 'the linker still needs all other names')
        self.stand_in(self.tool, 'sys.exit("broken")')
        done = self.run_tool(self.front, '-S', self.dir / 'Library', code=1)
        self.assertRegex(done.stderr, 'strip: error: .*Library: broken')
        self.assertEqual((self.dir / 'Library').read_bytes(), data)

    def test_an_extension_keeps_its_signature_on_its_way_into_the_app(self):
        path, out = self.file('Share', program(claims=GROUP)), self.dir / 'App'
        self.run_tool(self.front, '-D', '-S', path, '-o', out)
        self.assertEqual((out.read_bytes(), self.said(self.tool)), (program(claims=GROUP), []))
        self.run_tool(self.front, '-D', '-S', path)                                         # in its own place, before it is signed again
        self.run_tool(self.front, '-D', '-S', self.file('Plain', program(claims=None)), '-o', out)
        self.assertEqual(len(self.said(self.tool)), 2)

    def test_the_empty_first_page_of_a_program_is_no_such_segment(self):
        page = struct.pack('<II16sQQQQIIII', 0x19, 72, b'__PAGEZERO', 0, 1 << 32, 0, 0, 0, 0, 0, 0)
        self.assertTrue(self.strip(support.macho(2, page + segment(b'__TEXT', 0, PAGE, (b'__text',)), 2).ljust(PAGE, b'\0'), '-D', '-S')[1])

    def test_symbols_that_the_pointers_name_are_marked_before_swift_symbols_go(self):
        symbols = b''.join(struct.pack('<IBBHQ', 1, 0x01, 0, 0, 0) for _ in range(3))
        table = struct.pack('<IIIIII', 2, 24, PAGE, 3, PAGE + 48, 8) + struct.pack('<II12I', 0xb, 80, *[0] * 12) + struct.pack('<II', PAGE + 56, 3) + bytes(16)
        table = table[:24 + 56] + struct.pack('<II', PAGE + 56, 3) + bytes(16)              # where the table of the pointers' symbols is, and its length
        text = segment(b'__TEXT', 0, PAGE, (b'__text',))
        data = support.macho(6, text + table, 3).ljust(PAGE, b'\0') + symbols + b'\0_name\0\0' + struct.pack('<3I', 2, 0, 0x80000000)
        for options, marked in ((('-S', '-T'), [0x10, 0, 0x10]), (('-S',), [0, 0, 0])):
            after = self.strip(data, *options)[0]
            self.assertEqual([after[PAGE + 16 * number + 6] for number in range(3)], marked)
            self.assertEqual(len(after), len(data))

    def test_a_command_that_only_apples_linker_writes_is_taken_out(self):
        text = segment(b'__TEXT', 0, PAGE, (b'__text',))
        atoms, last = struct.pack('<IIII', 0x36, 16, PAGE, 8), struct.pack('<II', 0x1b, 24) + bytes(range(16))
        data = support.macho(6, text + atoms + last, 3).ljust(PAGE, b'\0') + b'payload!'
        after = self.strip(data, '-S', '-no_atom_info')[0]
        self.assertEqual(struct.unpack_from('<II', after, 16), (2, len(text + last)))
        self.assertEqual(after[32:32 + len(text + atoms + last)], text + last + bytes(16))
        self.assertEqual(after[PAGE:], b'payload!')
        self.assertEqual(self.strip(data, '-S')[0], data)

    def test_a_command_it_does_not_know_matters_only_when_there_is_something_to_strip(self):
        self.stand_in(self.tool, 'sys.exit("error: unsupported load command (cmd=0x1f)")')
        for stab, code in ((False, 0), (True, 1)):
            path = self.file('Library', library((b'__text',), stab))
            self.assertEqual(self.run_tool(self.front, '-S', path, code=code).returncode, code)
            self.assertEqual(path.read_bytes(), library((b'__text',), stab))
        self.assertEqual(self.run_tool(self.front, '-x', self.file('Library', library((b'__text',))), code=1).returncode, 1)

    def test_an_option_it_does_not_know_is_an_error(self):
        path = self.file('Library', library((b'__text',)))
        self.assertIn('-u', self.run_tool(self.front, '-u', path, code=1).stderr)



class BitcodeStrip(support.Case):
    """In a program each segment has its name; an object has one segment without a name, and in it the sections of all."""
    def image(self, *names, kind=2):
        return support.macho(kind, b''.join(segment(one.encode(), 0, 8) for one in names), len(names))

    def old(self, *names):
        """The same for a processor of 32 bits"""
        body = b''.join(struct.pack('<II16s', 0x1, 56, one.encode()) + bytes(32) for one in names)
        return struct.pack('<7I', 0xfeedface, 12, 9, 6, len(names), len(body), 0) + body

    def object(self, name):
        body = struct.pack('<II16sQQQQIIII', 0x19, 232, b'', 0, 8, 0, 8, 7, 7, 2, 0) + b''.join(struct.pack('<16s16sQQIIIIIIII', b'__x', one, *[0] * 10) for one in (b'__TEXT', name.encode()))
        return support.macho(1, body, 1)

    def files(self, name):
        return {'thin': self.image('__TEXT', name), 'universal': support.universal(self.image('__TEXT'), self.image('__TEXT', name)), 'for 32 bits too': support.universal(self.old('__TEXT', name), self.image('__TEXT')),
                'an archive': support.archive({'a.o': self.object('__DATA'), 'a_very_long_name.o': self.object(name)}, bsd=True), 'an object': self.object(name)}

    def strip(self, *words, code=0):
        return self.run_tool(support.ROOT / 'swb/bin/bitcode_strip', *words, code=code).stderr

    def test_a_file_without_bitcode_stays_as_it_is(self):
        out = self.dir / 'out/Flutter'
        for name, data in self.files('__DATA').items():
            path = self.file('Flutter', data)
            path.chmod(0o755)
            for words in ((path, '-m', '-o', path), ('-r', path, '-o', out)):              # Flutter's own form first: in its place
                with self.subTest(name, words=words):
                    self.strip(*words)
                    self.assertEqual((words[-1].read_bytes(), words[-1].stat().st_mode & 0o777), (data, 0o755))

    def test_bitcode_is_not_passed_on(self):
        for name, data in self.files('__LLVM').items():
            with self.subTest(name):
                self.assertIn('has bitcode in it', self.strip(self.file('Flutter', data), '-m', '-o', self.dir / 'out', code=1))
                self.assertFalse((self.dir / 'out').exists())

    def test_all_else_is_refused(self):
        path, out = self.file('Flutter', self.image('__TEXT')), self.dir / 'out'
        for words in ((path, '-l', '-o', out), (path, '-o', out), (path, '-r'), (path, path, '-r', '-o', out), (path, '-r', '-m', '-o', out)):
            self.assertIn('only INPUT -r|-m -o OUTPUT', self.strip(*words, code=1))
        self.assertIn('is no Mach-O file', self.strip(self.file('text', 'no program'), '-r', '-o', out, code=1))
        self.assertIn('No such file', self.strip(self.dir / 'gone', '-r', '-o', out, code=1))
        self.assertIn('is a broken file', self.strip(self.file('cut', self.image('__TEXT')[:40]), '-r', '-o', out, code=1))


if __name__ == '__main__':
    unittest.main()
