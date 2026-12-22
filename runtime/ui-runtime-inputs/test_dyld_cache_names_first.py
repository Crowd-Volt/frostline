"""The generator's names-first step on a small cache built here: no Apple file, no device."""
import mmap
import os
from pathlib import Path
import struct
import tempfile
import unittest

import dyld_cache as cache
from test_dyld_cache_trie import check_signature, signed_file

BASE = 0x180000000
SUB = BASE + 0x40000
SIZE = 0x20000
SEGMENT, UUID, ID, LOAD = 0x19, 0x1b, 0xd, 0xc


def command(cmd, text):
    body = text.encode() + b'\0'
    body += bytes(-len(body) % 8)
    return struct.pack('<II', cmd, 8 + len(body)) + body


def image(name, *, ids=1, segments=4):
    """An image's header: the segments, then its name, then what it links, as Apple's builder leaves them."""
    c = [command(SEGMENT, 'segment %d of %s' % (i, name)) for i in range(segments)]
    c += [command(ID, name)] * ids + [command(UUID, 'uuid'), command(LOAD, '/usr/lib/libSystem.B.dylib')]
    return struct.pack('<IiiIIIII', 0xfeedfacf, 0x100000c, 0, 6, len(c), sum(map(len, c)), 0, 0) + b''.join(c)


def commands(header):
    count, size = struct.unpack_from('<II', header, 16)
    out, at = [], 32
    for _ in range(count):
        cmd, n = struct.unpack_from('<II', header, at)
        out.append((cmd, bytes(header[at:at + n])))
        at += n
    assert at == 32 + size
    return out


class NamesFirst(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        self.main, self.sub = self.d / cache.BASE, self.d / (cache.BASE + '.01')

    def build(self, *images):
        """IMAGES (name, address, header) in one main file and one sub-cache, both signed."""
        for path, address in ((self.main, BASE), (self.sub, SUB)):
            signed_file(path, address, SIZE, b'')
        for path, address in ((self.main, BASE), (self.sub, SUB)):
            with path.open('r+b') as f, mmap.mmap(f.fileno(), 0) as mm:
                if path == self.main:
                    struct.pack_into('<II', mm, 0x1c0, 0x400, len(images))
                    for i, (name, at, _) in enumerate(images):
                        struct.pack_into('<QQQII', mm, 0x400 + 32 * i, at, 0, 0, 0x1000 + 256 * i, 0)
                        mm[0x1000 + 256 * i:0x1000 + 256 * i + len(name) + 1] = name.encode() + b'\0'
                for _, at, header in images:
                    if address <= at < address + SIZE:
                        mm[at - address:at - address + len(header)] = header
                cache._refresh_code_directory(mm, set(range(SIZE // 4096)))

    def header(self, at):
        path, address = (self.main, BASE) if at < SUB else (self.sub, SUB)
        return path.read_bytes()[at - address:]

    def test_the_name_comes_first_and_the_rest_keeps_its_order(self):
        # the second image's commands cross a page, the third is in the sub-cache
        images = [('/usr/lib/libobjc.A.dylib', BASE + 0x4000, image('/usr/lib/libobjc.A.dylib')),
                  ('/A.framework/A', BASE + 0x8f80, image('/A.framework/A', segments=9)),
                  ('/B.framework/B', SUB + 0x5000, image('/B.framework/B'))]
        self.build(*images)
        self.assertEqual(cache._names_first(self.d), 3)
        for name, at, old in images:
            with self.subTest(name):
                was, now = commands(old), commands(self.header(at))
                self.assertEqual(now[0], (ID, command(ID, name)))
                self.assertEqual(now[1:], [c for c in was if c[0] != ID])
                self.assertEqual(self.header(at)[:32], old[:32])
        check_signature(self, self.main)
        check_signature(self, self.sub)
        bytes_now = self.main.read_bytes(), self.sub.read_bytes()
        self.assertEqual(cache._names_first(self.d), 0)
        self.assertEqual((self.main.read_bytes(), self.sub.read_bytes()), bytes_now)

    def test_what_mldr_compares_byte_for_byte_stays(self):
        images = [(name, BASE + 0x4000 * (i + 1), image(name)) for i, name in enumerate(cache.NAME_STAYS)]
        self.build(*images)
        was = self.main.read_bytes()
        self.assertEqual(cache._names_first(self.d), 0)
        self.assertEqual(self.main.read_bytes(), was)

    def test_an_image_without_one_name_stays(self):
        self.build(('/none', BASE + 0x4000, image('/none', ids=0)), ('/two', BASE + 0x8000, image('/two', ids=2)))
        was = self.main.read_bytes()
        self.assertEqual(cache._names_first(self.d), 0)
        self.assertEqual(self.main.read_bytes(), was)

    def test_a_damaged_image_stops_the_generation(self):
        good = image('/A')
        size = struct.unpack_from('<I', good, 20)[0]
        for what, header, said in (
                ('no header', bytes(len(good)), 'no 64-bit header'),
                ('a command of no size', good[:32] + struct.pack('<II', SEGMENT, 0) + good[40:], 'malformed'),
                ('a command past the end', good[:32] + struct.pack('<II', SEGMENT, size + 8) + good[40:], 'malformed'),
                ('fewer commands than bytes', good[:16] + struct.pack('<I', 2) + good[20:], 'malformed')):
            with self.subTest(what):
                self.build(('/A', BASE + 0x4000, header))
                with self.assertRaisesRegex(ValueError, said):
                    cache._names_first(self.d)
        self.build(('/A', BASE + 0x30000, good))   # between the two files
        with self.assertRaisesRegex(ValueError, 'no 64-bit header'):
            cache._names_first(self.d)

    def test_a_file_another_generation_shares_is_never_written(self):
        self.build(('/A', BASE + 0x4000, image('/A')))
        os.link(self.main, self.d / 'held')
        was = self.main.read_bytes()
        with self.assertRaisesRegex(ValueError, 'shared cache file'):
            cache._names_first(self.d)
        self.assertEqual(self.main.read_bytes(), was)


if __name__ == '__main__':
    unittest.main()
