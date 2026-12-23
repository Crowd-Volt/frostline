"""The generator's names-first step on a small cache built here: no Apple file, no device."""
import json
import mmap
import os
from pathlib import Path
import struct
import tempfile
import unittest

import dyld_cache as cache
import test_dyld_cache_cross_mount as xm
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


class RenewsAnOlderCache(unittest.TestCase):
    """The first launch of a kit with this step takes the cache the kit before it built, copies it and moves the names there."""
    admit, carry = xm.CrossMountCarry.admit, xm.CrossMountCarry.carry

    def setUp(self):
        xm.CrossMountCarry.setUp(self)
        gen = dict(self.gen, generator=cache.GENERATOR_BEFORE_NAMES)
        self.main.chmod(0o600)
        with self.main.open('r+b') as f, mmap.mmap(f.fileno(), 0) as mm:
            for i, (name, _, _) in enumerate(cache.image_table(self.main)):
                header, at = image(name), 0x2000 + 0x400 * i
                mm[at:at + len(header)] = header
                struct.pack_into('<Q', mm, 0x800 + 32 * i, BASE + at)
            cache._refresh_code_directory(mm, set(range(4)))
        signed_file(self.sub_file(), SUB, 0x4000, b'')
        for p in (self.main, self.sub):
            p.chmod(0o444)
        receipt = json.loads(self.receipt.read_text())
        receipt.update(generation=gen, files=[{'name': p.name, 'bytes': p.stat().st_size, 'sha256': cache._file_sha256(p)} for p in (self.main, self.sub)])
        self.receipt.chmod(0o600)
        self.receipt.write_text(json.dumps(receipt))
        self.receipt.chmod(0o444)
        self.donor = self.directory.rename(self.root / cache.key(gen))
        self.new = dict(gen, generator=cache.GENERATOR, view='the next kit')

    def sub_file(self):
        self.sub.unlink()
        return self.sub

    def bytes_of(self, directory):
        return {p.name: p.read_bytes() for p in directory.rglob('*') if p.is_file()}

    def test_the_copy_has_the_names_first_and_the_older_cache_stays_as_it_is(self):
        for how, donors in (('the account built it', ()), ('the store published it', (self.donor,))):
            with self.subTest(how), xm.across(*donors):
                before, new = self.bytes_of(self.donor), dict(self.new, view=how)
                result = self.carry(new)
                self.assertEqual((result['state'], result['renewed'], result['copied']), ('carried', True, bool(donors)))
                target = self.root / cache.key(new)
                self.assertEqual(self.admit(new, read_only=True)['matched'], len(cache.HOST) + 1)
                rows, main = cache.image_table(target / cache.BASE), (target / cache.BASE).read_bytes()
                for i, (name, _, _) in enumerate(rows):
                    first = commands(main[0x2000 + 0x400 * i:])[0]
                    self.assertEqual(first == (ID, command(ID, name)), name not in cache.NAME_STAYS, name)
                self.assertEqual(json.loads((target / 'receipt.json').read_text())['names_first'], len(rows) - 1)
                check_signature(self, target / cache.BASE)
                check_signature(self, target / self.sub.name)
                self.assertEqual(self.bytes_of(self.donor), before)
                cache._remove_tree(target)   # the next one would take this one instead

    def test_a_cache_of_this_generator_is_taken_before_an_older_one(self):
        self.carry(self.new)
        os.utime(self.donor)   # the older one is newer on disk
        result = self.carry(dict(self.new, view='and one more'))
        self.assertEqual((result['from'], result['renewed']), (cache.key(self.new), False))

    def test_an_older_cache_that_would_have_to_move_and_one_of_another_generator_are_built_anew(self):
        with self.assertRaisesRegex(ValueError, 'older generator'):
            self.carry(dict(self.new, base_receipt='another seal'))
        with self.assertRaises(cache.NoDonor):
            self.carry(dict(self.new, generator='a later one'))
        self.assertEqual([p.name for p in self.root.iterdir() if '.carry-' in p.name], [])


if __name__ == '__main__':
    unittest.main()
