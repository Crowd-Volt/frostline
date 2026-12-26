"""swb/bin/mach-strip: what llvm-strip would spoil, and the commands it does not know."""
import struct
import unittest

import support
from support import universal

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


if __name__ == '__main__':
    unittest.main()
